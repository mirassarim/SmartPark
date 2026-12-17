# SmartPark · Highload Applications Final

SmartPark управляет парковочными местами, краткосрочными бронями и показаниями датчиков. Дашборд показывает карту, состояние реплики и журнал событий. В стенде две парковки по 12 мест. Датчики симулируются из интерфейса или через HTTP API.

![Архитектура SmartPark](docs/architecture.svg)

## Запуск

На Windows запустите Docker Desktop в режиме Linux containers. На macOS или Linux нужен Docker с Compose v2. Откройте терминал в каталоге с `compose.yaml` и подготовьте локальный файл `.env`.

Для нового стенда создайте два разных случайных пароля. В PowerShell выполните команду один раз в папке проекта без существующего `.env`.

```powershell
@("POSTGRES_PASSWORD=$([guid]::NewGuid().ToString('N'))", "REPLICATION_PASSWORD=$([guid]::NewGuid().ToString('N'))") | Out-File .env -Encoding ascii -NoClobber
```

На любой системе можно скопировать `.env.example` в `.env` и заполнить оба значения вручную. Если в Docker уже есть тома SmartPark, укажите действующие пароли из прежней конфигурации. PostgreSQL задаёт пароли при первой инициализации тома. Для запуска Python вне Compose задайте переменную окружения `PGPASSWORD` со значением `POSTGRES_PASSWORD`.

Запустите стенд.

```powershell
docker compose up -d --build
docker compose ps -a
docker compose logs bootstrap
```

Compose собирает общий образ `smartpark-app:local` через сервис `api`. Воркеры используют этот же локальный образ. Сборку и запуск также можно выполнить отдельно.

```powershell
docker compose build api
docker compose up -d --no-build
```

- Дашборд — [http://localhost:8000](http://localhost:8000).
- Интерактивное API — [http://localhost:8000/docs](http://localhost:8000/docs).
- Состояние приложения и PostgreSQL — [http://localhost:8000/api/diagnostics](http://localhost:8000/api/diagnostics).
- Состояние JetStream — [http://localhost:8222/jsz?accounts=true&streams=true&consumers=true](http://localhost:8222/jsz?accounts=true&streams=true&consumers=true). Порты соседних узлов — 8223 и 8224.

Проверьте, что `primary` и `api` стали healthy. Для одноразового сервиса `bootstrap` нормальное состояние — `Exited (0)`. Дождитесь запуска `relay`, `sensor` и `activity` перед использованием симулятора. Для чтения с реплики потребуется завершение её начального копирования. При первом запуске состав и код загружаются из registries Docker Hub и PyPI.

### Основной сценарий

1. Выберите Central Parking и свободное место A-01. Укажите время удержания, например 120 секунд, и забронируйте место.
2. Нажмите «Машина въехала». После обработки события место станет «Занято», при этом действующая бронь и её срок сохраняются.
3. Отмените бронь. Место останется физически занятым. Нажмите «Машина выехала», чтобы снова сделать его доступным.
4. Переключите источник на «Реплика». Чтение каталога выполнится на горячей реплике PostgreSQL. Все команды записи и проверка доступности используют primary.
5. Забронируйте свободное место на 5 секунд. После истечения срока оно снова доступно. В журнале появится событие истечения.

Остановить стенд с сохранением данных можно командой `docker compose down`. При следующем запуске тома БД и брокера будут подключены снова. Используйте `docker compose up -d --scale sensor=2 --scale relay=2` для демонстрации нескольких экземпляров фоновых воркеров. Скрипты проверок используют места B-01…B-12. Демо в дашборде удобно проводить на парковке A.

### Проверки для защиты

```powershell
docker compose exec api python -m scripts.verify
docker compose exec api python -m scripts.replay
docker compose exec api python -m scripts.load --requests 1000 --concurrency 64
docker compose exec api python -m scripts.load_sensors --per-spot 50 --concurrency 32
```

Схема создаётся при первом запуске. Диагностические SQL-запросы можно выполнить через PowerShell.

```powershell
Get-Content -Raw docs/inspect.sql | docker compose exec -T primary psql -U smartpark -d smartpark -v ON_ERROR_STOP=1
```

В Bash используйте `docker compose exec -T primary psql -U smartpark -d smartpark -v ON_ERROR_STOP=1 < docs/inspect.sql`.

Для проверки Raft нужен Python 3.10+ на хосте. Сценарий останавливает узлы только локального стенда и запускает их снова после теста.

```powershell
py -3 -m scripts.chaos
```

На macOS или Linux запустите `python3 -m scripts.chaos`. Если во время эксперимента закрыть терминал, восстановите брокер командой `docker compose start nats1 nats2 nats3`.

## API

| Метод и путь | Назначение | Результат |
|---|---|---|
| `GET /api/lots` | Парковки | `200` |
| `GET /api/lots/{lot_id}/spots?source=primary` | Карта, значение `replica` включает чтение с реплики | `200` |
| `POST /api/lots/{lot_id}/spots/{spot_id}/reservations` | Бронь на 5–900 секунд. Заголовок `Idempotency-Key` содержит UUID | `201` при создании, `200` при повторе, `409` при конфликте |
| `GET /api/lots/{lot_id}/reservations/{id}` | Сохранённый статус и признак `is_effective` | `200` |
| `DELETE /api/lots/{lot_id}/reservations/{id}` | Отмена, повтор возвращает текущее закрытое состояние | `200` |
| `POST /api/sensors/readings` | Публикация показания датчика. Повтор передаёт те же `event_id` и тело | `202` после PubAck, `503` при отсутствии подтверждения |
| `GET /api/lots/{lot_id}/spots/{spot_id}/readings` | История с исходом `applied` или `stale` | `200` |
| `GET /api/lots/{lot_id}/activity` | Журнал событий с указанием места и времени | `200` |

Пример тела бронирования — `{"hold_seconds": 120}`. Ключ идемпотентности действует в области одного места `(lot_id, spot_id)`. Тот же ключ с другой длительностью даёт `409`. При тайм-ауте повторите запрос с прежним ключом. Вернувшийся объект отражает текущий статус исходной брони, даже если она уже истекла или отменена.

Так выглядит показание для Swagger UI.

```json
{
  "lot_id": 1,
  "spot_id": 1,
  "event_id": "38190754-3a9b-459d-a878-e303c3d712bb",
  "sequence": 1,
  "occupied": true,
  "observed_at": "2026-12-15T10:00:00+05:00"
}
```

Для нового показания укажите новый UUID и число больше `last_sensor_sequence` места. Счётчик должен переживать перезапуск реального датчика. Сервер использует `sequence` как версию показания, а `observed_at` сохраняет для истории. Время брони определяет PostgreSQL. `202` подтверждает приём брокером. Обновление карты идёт асинхронно через consumer.

## Файлы

| Путь | Назначение |
|---|---|
| `app/api.py`, `app/repository.py` | HTTP, транзакции и SQL бизнес-операций |
| `app/broker.py`, `app/worker.py`, `app/models.py` | JetStream, outbox relay, consumers, контракты |
| `db/`, `nats/`, `compose.yaml`, `Dockerfile` | DDL, streaming replication и конфигурация стенда |
| `web/` | Дашборд и симулятор |
| `scripts/`, `docs/inspect.sql` | Проверки, сбои, нагрузка и SQL для защиты |
| [docs/DEFENSE.md](docs/DEFENSE.md) | Матрица требований, детали архитектуры и план защиты |
| [docs/RESULTS.md](docs/RESULTS.md) | Фактические результаты проверок и условия измерений |
| [docs/SmartPark-Architecture.pdf](docs/SmartPark-Architecture.pdf) | Диаграмма для сдачи |

Это локальный учебный стенд. У API нет аутентификации, пользовательских аккаунтов и изоляции брони по владельцам. Compose публикует интерфейс и мониторинг на loopback. Узлы и тома размещены на одном хосте. Автоматическое переключение SQL primary не настроено. Для учебной эксплуатации ведётся полная история и мониторится занятое хранилище.
