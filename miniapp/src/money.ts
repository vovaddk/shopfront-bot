import type { Language } from './api'

const LOCALE = { uk: 'uk-UA', en: 'en-GB' }

function format(currency: string, language: Language, whole: boolean): Intl.NumberFormat {
  return new Intl.NumberFormat(LOCALE[language], {
    style: 'currency',
    currency,
    currencyDisplay: 'narrowSymbol',
    ...(whole ? { maximumFractionDigits: 0, minimumFractionDigits: 0 } : {}),
  })
}

function exponent(currency: string): number {
  return new Intl.NumberFormat('en', { style: 'currency', currency }).resolvedOptions()
    .maximumFractionDigits as number
}

/** Text of an amount in the smallest units. "1 240 ₴", but "1 240,50 ₴". */
export function money(minor: number, currency: string, language: Language): string {
  const unit = 10 ** exponent(currency)
  return format(currency, language, minor % unit === 0).format(minor / unit)
}

/** The same amount cut into pieces for a price tag. */
export function tag(
  minor: number,
  currency: string,
  language: Language,
): { before: string; whole: string; cents: string; after: string } {
  const digits = exponent(currency)
  const whole = Math.floor(minor / 10 ** digits)
  const rest = minor % 10 ** digits
  const parts = format(currency, language, true).formatToParts(whole)
  const symbol = parts.find((part) => part.type === 'currency')?.value ?? currency
  const first = parts[0]?.type === 'currency'
  return {
    before: first ? symbol : '',
    whole: parts
      .filter((part) => part.type === 'integer' || part.type === 'group')
      .map((part) => part.value)
      .join(''),
    cents: rest === 0 ? '' : String(rest).padStart(digits, '0'),
    after: first ? '' : symbol,
  }
}
