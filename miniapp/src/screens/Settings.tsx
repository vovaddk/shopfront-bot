import type { Language } from '../api'
import { explain, useShop } from '../shop'
import { askToWrite } from '../telegram'
import { TEXTS } from '../i18n'
import { Title } from '../ui'

const LANGUAGES: [Language, string][] = [
  ['uk', 'Українська'],
  ['en', 'English'],
]

export function Settings() {
  const { api, session, language, t, setBuyer, say } = useShop()
  const { reminders, can_message } = session.buyer

  const save = async (change: { language?: Language; reminders?: boolean }): Promise<void> => {
    try {
      await api.call('PUT', '/preferences', change)
      setBuyer(change)
      say(TEXTS[change.language ?? language].saved)
    } catch (error) {
      say(explain(t, error))
    }
  }

  const remind = async (on: boolean): Promise<void> => {
    if (on && !can_message) {
      if (!(await askToWrite())) {
        say(t.reminders_denied)
        return
      }
      setBuyer({ can_message: true })
    }
    await save({ reminders: on })
  }

  return (
    <>
      <Title>{t.settings}</Title>
      <fieldset className="paper choices">
        <legend>{t.language}</legend>
        {LANGUAGES.map(([code, name]) => (
          <div key={code}>
            <input
              type="radio"
              id={code}
              name="language"
              checked={language === code}
              onChange={() => void save({ language: code })}
            />
            <label htmlFor={code} lang={code}>
              {name}
            </label>
          </div>
        ))}
      </fieldset>
      <div className="paper switch">
        <input
          type="checkbox"
          role="switch"
          id="reminders"
          checked={reminders}
          aria-describedby="reminders-hint"
          onChange={(event) => void remind(event.target.checked)}
        />
        <label htmlFor="reminders">{t.reminders}</label>
        <p id="reminders-hint">{t.reminders_hint}</p>
      </div>
      <section className="paper">
        <h2>{t.data}</h2>
        <p>{t.data_text}</p>
      </section>
    </>
  )
}
