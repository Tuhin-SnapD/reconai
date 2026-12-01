FROM node:22-alpine AS frontend-build

WORKDIR /ui
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend ./
RUN npm run build

FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONPATH=/app/backend

WORKDIR /app
COPY pyproject.toml README.md alembic.ini ./
COPY backend ./backend
COPY --from=frontend-build /ui/dist ./frontend-dist
RUN pip install --no-cache-dir .

EXPOSE 8000
CMD ["uvicorn", "reconai.main:app", "--host", "0.0.0.0", "--port", "8000"]
