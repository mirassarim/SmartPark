FROM python:3.12-slim
WORKDIR /srv/smartpark
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY app app
COPY web web
COPY scripts scripts
RUN useradd --system --uid 10001 smartpark
USER smartpark
CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"]
