FROM nginx:alpine
RUN apk add --no-cache openssl && \
    mkdir -p /etc/nginx/certs && \
    openssl req -x509 -nodes -days 365 -newkey rsa:2048 \
      -keyout /etc/nginx/certs/hospedasync.key \
      -out /etc/nginx/certs/hospedasync.crt \
      -subj "/C=BR/ST=MG/L=PocosDeCaldas/O=IFSULDEMINAS/OU=SistemasDistribuidos/CN=localhost"
COPY nginx.conf /etc/nginx/conf.d/default.conf