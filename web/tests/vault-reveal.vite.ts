import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';
export default defineConfig({plugins: [react()], build: {
  rollupOptions: {input: new URL('./vault-reveal.html', import.meta.url).pathname},
}});
