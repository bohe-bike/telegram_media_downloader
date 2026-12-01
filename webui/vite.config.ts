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
      '/preview_organize_entry': 'http://127.0.0.1:5000',
      '/get_organize_rules': 'http://127.0.0.1:5000',
      '/save_organize_rule': 'http://127.0.0.1:5000',
      '/delete_organize_rule': 'http://127.0.0.1:5000',
      '/get_organize_backups': 'http://127.0.0.1:5000',
      '/rollback_organize_backup': 'http://127.0.0.1:5000',
      '/cleanup_organize_backups': 'http://127.0.0.1:5000',
      '/get_logs': 'http://127.0.0.1:5000',
      '/stream_logs': 'http://127.0.0.1:5000',
      '/clear_logs': 'http://127.0.0.1:5000',
      '/cancel_download_task': 'http://127.0.0.1:5000',
      '/retry_download_task': 'http://127.0.0.1:5000',
      '/get_settings': 'http://127.0.0.1:5000',
      '/save_settings': 'http://127.0.0.1:5000',
      '/get_analytics': 'http://127.0.0.1:5000',
      '/get_history': 'http://127.0.0.1:5000',
      '/get_fingerprints': 'http://127.0.0.1:5000',
      '/delete_fingerprint': 'http://127.0.0.1:5000',
      '/create_download_task': 'http://127.0.0.1:5000',
      '/test_notification': 'http://127.0.0.1:5000',
      '/login': 'http://127.0.0.1:5000',
      '/logout': 'http://127.0.0.1:5000',
      '/auth_status': 'http://127.0.0.1:5000',
    },
  },
})
