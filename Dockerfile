FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.13-slim
WORKDIR /app
COPY backend/pyproject.toml backend/
RUN mkdir -p backend/resolvedesk && touch backend/resolvedesk/__init__.py && pip install --no-cache-dir -e backend
COPY backend/ backend/
COPY kb/ kb/
COPY evals/ evals/
COPY loadtest/ loadtest/
COPY --from=web /web/dist frontend/dist
RUN useradd --system app && chown -R app evals/results
USER app
EXPOSE 8000
CMD ["uvicorn", "resolvedesk.api:app", "--host", "0.0.0.0", "--port", "8000"]
