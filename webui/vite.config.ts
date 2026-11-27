import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

// 构建产物直接输出到 Flask 的静态目录，供 web.py 托管
export default defineConfig({
  plugins: [react()],
  base: '/app/',
  build: {
    outDir: '../module/static/app',
    emptyOutDir: true,
  },
  server: {
    port: 5199,
    proxy: {
      // 本地开发时把接口代理到 Flask（默认 5000 / 见 config.yaml web_host/web_port）
      '/get_download_list': 'http://127.0.0.1:5000',
      '/get_download_summary': 'http://127.0.0.1:5000',
      '/get_download_status': 'http://127.0.0.1:5000',
      '/get_app_version': 'http://127.0.0.1:5000',
      '/set_download_state': 'http://127.0.0.1:5000',
      '/get_organize_plan': 'http://127.0.0.1:5000',
      '/refresh_organize_plan': 'http://127.0.0.1:5000',
      '/execute_organize_plan': 'http://127.0.0.1:5000',
      '/get_organize_execute_status': 'http://127.0.0.1:5000',
      '/update_organize_entry': 'http://127.0.0.1:5000',
      '/login': 'http://127.0.0.1:5000',
      '/logout': 'http://127.0.0.1:5000',
      '/auth_status': 'http://127.0.0.1:5000',
    },
  },
})
