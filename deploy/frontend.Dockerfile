# TeamHarness 前端镜像（规则库管理界面）
#
# 纯静态文件（HTML + JS + CDN 引入），nginx 托管。
# 无需 Node.js 构建，直接复制文件到 nginx html 目录。

FROM nginx:1.27-alpine

# 复制前端静态文件
COPY frontend/index.html /usr/share/nginx/html/index.html
COPY frontend/app.js /usr/share/nginx/html/app.js
COPY frontend/glass.css /usr/share/nginx/html/glass.css
COPY frontend/app.css /usr/share/nginx/html/app.css
COPY frontend/services/ /usr/share/nginx/html/services/
# vendor/：本地化的 Vue / Element Plus 资源（内网部署不依赖 unpkg.com 等外网 CDN）
COPY frontend/vendor/ /usr/share/nginx/html/vendor/

# nginx 配置由 docker-compose 挂载（含前端路由 + API 反代）
EXPOSE 80

CMD ["nginx", "-g", "daemon off;"]
