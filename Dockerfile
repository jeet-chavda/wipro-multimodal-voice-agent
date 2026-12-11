FROM python:3.12-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PIP_NO_CACHE_DIR=1
WORKDIR /app
COPY requirements.txt .
RUN python -m pip install -r requirements.txt
COPY backend backend
COPY frontend frontend
RUN useradd --uid 10001 --create-home wipro
USER wipro
EXPOSE 8000
CMD ["python", "-m", "backend", "--container"]
