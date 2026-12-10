FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt
COPY bot ./bot
RUN useradd -u 1000 -m agent && mkdir /data && chown agent /data
USER agent
VOLUME /data
CMD ["python", "-m", "bot.main"]
