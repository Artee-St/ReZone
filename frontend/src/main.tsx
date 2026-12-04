import { StrictMode } from 'react'
import { createRoot } from 'react-dom/client'
import App from './App'
import { StoreProvider } from './state/store'
import './styles/tokens.css'
import './styles/base.css'
import './styles/squircle.css'
import './styles/layout.css'
import './styles/controls.css'
import './styles/sidebar.css'
import './styles/conversation.css'
import './styles/models.css'

const root = document.getElementById('root')
if (!root) throw new Error('Missing #root element')

createRoot(root).render(
  <StrictMode>
    <StoreProvider>
      <App />
    </StoreProvider>
  </StrictMode>,
)
