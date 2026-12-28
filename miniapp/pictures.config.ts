import config from './playwright.config'

/** Pictures for the README: `npm run pictures`. */
export default { ...config, testDir: 'pictures', projects: config.projects?.slice(0, 1) ?? [] }
