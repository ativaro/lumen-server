import {defineConfig} from 'vite';
import react from '@vitejs/plugin-react';
export default defineConfig({plugins:[react()],cacheDir:'../../evidence/vite-cache',server:{host:'127.0.0.1',port:45949,strictPort:true,fs:{allow:['.','/home/user/Documents/work/lumen-server/web/node_modules','/home/user/.local/state/lumen/project-server-parity-20261019/source/web/node_modules']}}});
