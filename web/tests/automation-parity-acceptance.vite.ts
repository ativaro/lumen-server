import {realpathSync} from 'node:fs';
import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';
export default defineConfig({plugins:[react()], cacheDir:'../../qa-vite-cache',
  server:{host:'127.0.0.1', port:18879, strictPort:true,
    fs:{allow:['.',realpathSync(new URL('../node_modules',import.meta.url))]}}});
