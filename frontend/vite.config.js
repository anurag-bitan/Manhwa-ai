import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

// https://vite.dev/config/
// No COOP/COEP headers: `Cross-Origin-Opener-Policy: same-origin` breaks
// Firebase's Google sign-in pop-up, and the video maker (WebCodecs) does not
// need cross-origin isolation.
export default defineConfig({
  plugins: [
    react(),
    tailwindcss()
  ],
})
