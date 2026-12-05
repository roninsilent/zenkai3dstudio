# Zenkai3D · la passarel·la de les impressores, en un contenidor.
# Només Python i la biblioteca estàndard: res a instal·lar a part.
FROM python:3.12-alpine
LABEL org.opencontainers.image.source="https://github.com/roninsilent/zenkai3dstudio"
LABEL org.opencontainers.image.description="Passarel·la entre les impressores Bambu Lab i l'inventari de filament de Zenkai3D"

RUN apk add --no-cache tzdata
WORKDIR /app
COPY pont.py bambu.py mqtt_mini.py diagnosi.py gestio.html ./

ENV ZP_DADES=/dades \
    ZP_PORT=8070 \
    TZ=Europe/Madrid \
    PYTHONUNBUFFERED=1
VOLUME /dades
EXPOSE 8070

HEALTHCHECK --interval=60s --timeout=5s --start-period=20s \
  CMD wget -qO- "http://127.0.0.1:${ZP_PORT}/" >/dev/null 2>&1 || exit 1

CMD ["python3", "pont.py"]
