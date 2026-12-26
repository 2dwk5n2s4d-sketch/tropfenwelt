ARG BUILD_FROM
FROM ${BUILD_FROM}

# Nur Python aus Alpine – der Server nutzt ausschließlich die Standardbibliothek
RUN apk add --no-cache python3 tzdata

WORKDIR /app
COPY server.py odoo.py helfer.py /app/
COPY www /app/www

CMD ["python3", "-u", "/app/server.py"]
