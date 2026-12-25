FROM node:24-alpine AS build

WORKDIR /repo/成都修茈科技有限公司/MODstore_deploy/market
COPY ["成都修茈科技有限公司/MODstore_deploy/market/", "./"]
RUN node scripts/build-static.mjs

FROM nginx:1.27-alpine

COPY ["成都修茈科技有限公司/MODstore_deploy/market/nginx-errors/", "/etc/nginx/errors/"]
COPY ["成都修茈科技有限公司/MODstore_deploy/market/nginx-snippets/", "/etc/nginx/snippets/"]
COPY ["成都修茈科技有限公司/MODstore_deploy/market/nginx.conf", "/etc/nginx/conf.d/default.conf"]
COPY --from=build /repo/成都修茈科技有限公司/MODstore_deploy/market/dist /usr/share/nginx/html/market

EXPOSE 80
