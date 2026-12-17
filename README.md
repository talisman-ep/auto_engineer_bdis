# Автомобілі та Інженери

Курсова робота з дисципліни «Бази даних та інформаційні системи» (КПІ, ФПМ), варіант 13.

Команда: Пилипчук Євгеній (КМ-43), Кваченко Дмитро (КМ-43), Нагнойний Єгор (КМ-42).

## Технології

- Python, FastAPI, asyncio
- MongoDB: основне сховище, 3 шарди по 3 репліки
- Elasticsearch: повнотекстовий і нечіткий пошук оглядів
- Neo4j: зв'язки інженерів, авто й технологій, рекомендації
- Redis: кеш пошуку та налаштування керування
- RabbitMQ: черги запису
- Docker Compose

## Можливості

- Генератор даних (132 профілі моделей від 42 виробників)
- Каталог із фільтрами, сторінка інженера, пошук з підсвічуванням
- Керування швидкістю запису й читання, стан вузлів і логи у вебінтерфейсі
- Стійкість до відмов: backpressure, circuit breaker, повторна доставка без дублів
- Часткове та повне видалення даних, міграція в реляційну БД

## Запуск

```bash
docker compose up -d --build --wait
docker compose run --rm --no-deps backend python -m backend.sharding init-replicas
docker compose run --rm --no-deps backend python -m backend.sharding init-cluster
```

Вебінтерфейс: http://localhost:8000 (Swagger: http://localhost:8000/docs). Генератор запускається з вебінтерфейсу.

## Видалення даних

```bash
docker compose run --rm --no-deps backend python -m backend.purge --limit 1000         # лише показати
docker compose run --rm --no-deps backend python -m backend.purge --limit 1000 --yes   # видалити
```

Замість `--limit` можна `--brand BMW`, `--year-to 2000` або `--all`.

## Тести

```bash
docker compose run --rm --no-deps -e MONGO_TEST_DSN=mongodb://mongo:27017 -e RUN_REDIS_INTEGRATION=1 backend python -m unittest discover -s tests -v
```

Навантажувальні:

```bash
docker compose run --rm --no-deps backend python -m backend.load_test read
docker compose run --rm --no-deps backend python -m backend.load_test write
```
