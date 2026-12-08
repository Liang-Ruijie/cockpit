import { defineConfig } from 'vite'

export default defineConfig({
  server: {
    proxy: {
      // 开发时把 API 请求转发到本地 FastAPI
      '/api': 'http://127.0.0.1:8000',
      '/_AMapService': 'http://127.0.0.1:8000',
    },
  },
})
