"""A real WordPress with WooCommerce and the bridge plugin, without Docker.

It needs PHP and a MySQL or MariaDB server. The tests and the demo use it.

    TEST_WP, TEST_WC        versions
    TEST_MYSQL              host:port, by default 127.0.0.1:3306
    TEST_MYSQL_USER         by default root
    TEST_MYSQL_PASSWORD     by default root
    TEST_ORDER_STORAGE      `tables` (default) or `posts`
    TEST_DOWNLOADS          folder with archives, by default .cache/downloads
"""

import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
import zipfile
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / ".cache"
PLUGIN = ROOT / "wordpress" / "shopfront-bridge"
SUPPORT = ROOT / "tests" / "wordpress"
WP = os.environ.get("TEST_WP", "7.2")
WC = os.environ.get("TEST_WC", "11.4.1")
PHP_EXTENSIONS = ("curl", "exif", "fileinfo", "gd", "intl", "mbstring", "mysqli", "openssl", "zip")


@dataclass
class Site:
    """A running shop. Every address shows the same shop, but each has a PHP process of its own."""

    folder: Path
    urls: list[str]
    about: str
    log: Path
    access: dict[str, str] = field(default_factory=dict)

    def do(self, action: str, **values: Any) -> dict[str, Any]:
        """Do what a manager does in the admin. See tests/wordpress/testing.php."""
        request = urllib.request.Request(
            f"{self.urls[0]}/__test/{action}",
            data=json.dumps(values).encode(),
            headers={"Content-Type": "application/json"},
        )
        with urllib.request.urlopen(request, timeout=60) as response:
            text = response.read().decode()
        try:
            return dict(json.loads(text) or {})
        except ValueError:
            raise RuntimeError(f"{action}: {text[:500]}") from None

    def fault(self, hook: str, kind: str, priority: int = 1) -> Path:
        """Make the next process that reaches the hook `die` or `pause` there, or `undo` its
        transaction."""
        folder = self.folder / "wp-content" / "faults"
        folder.mkdir(exist_ok=True)
        file = folder / f"{hook}.{priority}.{kind}"
        file.touch()
        return file.with_name(file.name + "d")


def php_environment() -> dict[str, str]:
    """PHP for Windows ships the extensions switched off. An extra ini file switches them on for
    these processes only and leaves the configuration of PHP alone."""
    code = "echo PHP_BINARY, PHP_EOL, implode(PHP_EOL, get_loaded_extensions());"
    found = subprocess.run(["php", "-r", code], capture_output=True, text=True, check=True)
    binary, *loaded = found.stdout.split()
    missing = [name for name in PHP_EXTENSIONS if name not in map(str.lower, loaded)]
    folder = CACHE / "php"
    folder.mkdir(parents=True, exist_ok=True)
    lines = ["memory_limit=512M", "opcache.enable_cli=1", "upload_max_filesize=8M"]
    if missing:
        extensions = Path(binary).parent / "ext"
        absent = [name for name in missing if not (extensions / f"php_{name}.dll").exists()]
        if absent:
            raise RuntimeError(f"PHP has no {', '.join(absent)}. Please install the extensions.")
        lines = [
            f'extension_dir="{extensions}"',
            *(f"extension={name}" for name in missing),
            *lines,
        ]
    (folder / "shopfront.ini").write_text("\n".join(lines) + "\n", encoding="utf-8")
    # An empty first entry keeps the folder that PHP was built with.
    scan = os.environ.get("PHP_INI_SCAN_DIR", "")
    return os.environ | {"PHP_INI_SCAN_DIR": f"{scan}{os.pathsep}{folder}"}


def prepare() -> Path:
    """Unpack WordPress and WooCommerce once, and put today's plugin there."""
    work = CACHE / f"site-{WP}-{WC}"
    site = work / "wordpress"
    if not (work / "complete").exists():
        shutil.rmtree(work, ignore_errors=True)
        _unpack(_download(f"wordpress-{WP}.zip", "https://wordpress.org/"), work)
        archive = _download(f"woocommerce.{WC}.zip", "https://downloads.wordpress.org/plugin/")
        _unpack(archive, site / "wp-content" / "plugins")
        (work / "complete").touch()
    shutil.copy(SUPPORT / "wp-config.php", site / "wp-config.php")
    (site / "wp-content" / "mu-plugins").mkdir(exist_ok=True)
    shutil.copy(SUPPORT / "testing.php", site / "wp-content" / "mu-plugins" / "testing.php")
    shutil.rmtree(site / "wp-content" / "faults", ignore_errors=True)
    target = site / "wp-content" / "plugins" / "shopfront-bridge"
    shutil.rmtree(target, ignore_errors=True)
    shutil.copytree(PLUGIN, target)
    return site


@contextmanager
def running(name: str = "tests", processes: int = 2) -> Iterator[Site]:
    """Install a fresh shop and serve it."""
    folder = prepare()
    log = CACHE / f"wordpress-{name}.log"
    log.unlink(missing_ok=True)
    env = php_environment() | {
        "TEST_SITE": folder.as_posix(),
        "TEST_DB_HOST": os.environ.get("TEST_MYSQL", "127.0.0.1:3306"),
        "TEST_DB_USER": os.environ.get("TEST_MYSQL_USER", "root"),
        "TEST_DB_PASSWORD": os.environ.get("TEST_MYSQL_PASSWORD", "root"),
        "TEST_DB_NAME": f"shopfront_{name}",
        "TEST_ERROR_LOG": log.as_posix(),
        "TEST_ORDER_STORAGE": os.environ.get("TEST_ORDER_STORAGE", "tables"),
    }
    about = ""
    for step in ("wordpress", "shop"):
        done = subprocess.run(
            ["php", str(SUPPORT / "install.php"), step],
            env=env, capture_output=True, text=True, encoding="utf-8", check=False,
        )  # fmt: skip
        if done.returncode:
            raise RuntimeError(f"Installing the shop failed:\n{done.stdout}\n{done.stderr}")
        about = done.stdout.strip()
    log.unlink(missing_ok=True)  # the first request of WooCommerce complains about missing tables

    servers, urls = [], []
    output = (CACHE / f"php-{name}.log").open("w")
    try:
        for _ in range(processes):
            port = _free_port()
            servers.append(
                subprocess.Popen(
                    # The action that installs PHP in CI turns the JIT on, PHP itself leaves it off.
                    # PHP 8.1 died there once in the middle of an order, most likely because of it.
                    [
                        "php", "-d", "opcache.jit=disable",
                        "-S", f"127.0.0.1:{port}", "-t", str(folder),
                    ],
                    env=env, stdout=output, stderr=output, cwd=folder,
                )
            )  # fmt: skip
            urls.append(f"http://127.0.0.1:{port}")
        for url in urls:
            _wait_for(url)
        yield Site(folder, urls, about, log)
    finally:
        crashed = [code for server in servers if (code := server.poll()) is not None]
        for server in servers:
            server.terminate()
        for server in servers:
            server.wait(10)
        output.close()
        if crashed:  # otherwise the tests only say that nobody answers
            print(f"PHP stopped by itself, exit codes {crashed}", file=sys.stderr)


def _download(name: str, base: str) -> Path:
    folder = Path(os.environ.get("TEST_DOWNLOADS", CACHE / "downloads"))
    file = folder / name
    if not file.exists():
        print(f"Downloading {base}{name}", file=sys.stderr)
        folder.mkdir(parents=True, exist_ok=True)
        part = file.with_suffix(".part")
        with urllib.request.urlopen(base + name, timeout=120) as source, part.open("wb") as target:
            shutil.copyfileobj(source, target)
        part.replace(file)
    return file


def _unpack(archive: Path, folder: Path) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(archive) as packed:
        packed.extractall(folder)


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _wait_for(url: str) -> None:
    for _ in range(300):
        try:
            urllib.request.urlopen(f"{url}/wp-json/", timeout=30).close()
            return
        except OSError:
            time.sleep(0.1)
    raise RuntimeError(f"{url} does not answer")
