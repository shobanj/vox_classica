import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

// `npm run dev` serves the screens with live reload and passes API calls to `uv run studio.py`
export default defineConfig({
  plugins: [react()],
  server: { proxy: { '/api': 'http://127.0.0.1:8765' } },
})
