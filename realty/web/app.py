"""Backend сайта. Пока только проверка, что сервис жив; API таблицы и карты — этап 1."""

from fastapi import FastAPI

app = FastAPI(title="Платформа сделок с недвижимостью")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok"}
