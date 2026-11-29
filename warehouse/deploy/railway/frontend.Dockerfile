FROM node:22-alpine AS build
WORKDIR /build
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/index.html frontend/tsconfig.json frontend/vite.config.ts ./
COPY frontend/src ./src
COPY frontend/control ./control
# Verify every deployed Alembic head is accepted by the frontend readiness gates.
# Tests and migration sources stay in the builder stage, never the public nginx image.
COPY frontend/tests ./tests
COPY backend/alembic/versions ./backend/alembic/versions
ARG VITE_WAREHOUSE_MARKET_REFERENCE_ENABLED=true
ENV VITE_WAREHOUSE_MARKET_REFERENCE_ENABLED=$VITE_WAREHOUSE_MARKET_REFERENCE_ENABLED
ARG VITE_WAREHOUSE_STORED_PRICE_REFERENCE_ENABLED=false
ENV VITE_WAREHOUSE_STORED_PRICE_REFERENCE_ENABLED=$VITE_WAREHOUSE_STORED_PRICE_REFERENCE_ENABLED
RUN npm run build

FROM nginx:1.28-alpine
COPY --from=build /build/dist /usr/share/nginx/html
COPY deploy/railway/nginx/nginx.conf /etc/nginx/nginx.conf
COPY deploy/railway/nginx/server.conf.template /etc/nginx/warehouse-server.conf.template
COPY deploy/railway/frontend-start.sh /usr/local/bin/warehouse-frontend
RUN chmod 755 /usr/local/bin/warehouse-frontend && \
    chmod -R a=rX /usr/share/nginx/html /etc/nginx/nginx.conf /etc/nginx/warehouse-server.conf.template
USER nginx
ENV PORT=8080
EXPOSE 8080
ENTRYPOINT ["/usr/local/bin/warehouse-frontend"]
