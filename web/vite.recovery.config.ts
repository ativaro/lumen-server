import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
export default defineConfig({plugins:[react()], publicDir:false, build:{outDir:"dist-recovery", rollupOptions:{input:"recovery.html"}}, server:{proxy:{"/api":"http://127.0.0.1:8095"}}});
