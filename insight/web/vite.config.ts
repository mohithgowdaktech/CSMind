import react from '@vitejs/plugin-react'
import { defineConfig } from 'vite'

const api = 'http://127.0.0.1:8770'

export default defineConfig({
  plugins: [react()],
  // The API's content security policy does not allow data: URLs.
  build: { assetsInlineLimit: 0 },
  server: { proxy: { '/v1': api, '/config': api } },
})
