import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import { realpathSync } from "node:fs";
export default defineConfig({ plugins:[react()], server:{ host:"127.0.0.1",port:18323,strictPort:true,fs:{allow:[realpathSync("."),realpathSync("node_modules")]},proxy:{"/api":"http://127.0.0.1:18324"}} });
