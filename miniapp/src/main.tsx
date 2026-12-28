import '@fontsource-variable/sofia-sans/index.css'
import '@fontsource-variable/sofia-sans-extra-condensed/index.css'
import './styles.css'

import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'

import { App } from './App'
import { start } from './telegram'

start()
const root = document.getElementById('root')
if (root) {
  createRoot(root).render(
    <StrictMode>
      <App />
    </StrictMode>,
  )
}
