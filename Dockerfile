FROM python:3.12-slim

WORKDIR /app

RUN pip install --no-cache-dir websocket-client

COPY main.py strategy.py mexc_futures_live.py mexc_futures.py ./

EXPOSE 3000

CMD ["python", "-u", "main.py"]
