# Сохранённые исторические трассы

Старые трассы доступны: после запуска Compose локальный API Langfuse вернул
сохранённые наблюдения от 7 декабря 2026 года. Здесь сохранена реальная выгрузка
метаданных, а не заново сгенерированные или реконструированные события.

| Файл | trace_id | Что видно |
| --- | --- | --- |
| [indexing.json](indexing.json) | `52217296a9654c3eab1b7347eb845dfe` | model → tools → MCP upsert → model; `ok=true` |
| [search.json](search.json) | `f577fb19a34201231d8f117eb926a041` | Поиск через локальную обёртку и MCP; `ok=true` |
| [path_sync.json](path_sync.json) | `edb1834c39be7941dc07eb7a5effade8` | Синхронизация пути через MCP, чтение и запись каталога |
| [step_limit.json](step_limit.json) | `ead6008512d77aab8296f684fefa4690` | Прерванный старый запрос: 30 LLM-вызовов, 30 исполнений tools, предел 60 шагов |

Успешные примеры относятся к одной прежней сессии
`a325e3f3c6704ad4a9a0186fad691318`. Исторический лимит 60 был впоследствии повышен
до 300. Файл ошибки показывает уже выполненные успешные записи и отдельные ошибки
`excerpt_too_large`/`excerpt_not_prepared`, после которых модель продолжала работу.

Выгрузка включает время, идентификаторы трасс и наблюдений, родительские связи,
имена model/tools/MCP, уровни ошибок и булевы результаты локальных tools.
Тексты пользовательских документов и полные input/output намеренно исключены;
полный диалог учебного примера следует смотреть в новой демонстрационной трассе.
Каждый файл содержит `exported_at`, `io_included=false`, число наблюдений и счётчики.
`traceId` связывает события одного хода, `parentObservationId` — вложенность.
Внутренние UUID callback-run в этом API отдельно не экспортируются.

Трассы хранятся вне папки репозитория в Docker named volumes:

- `excerpts_langfuse-clickhouse-data` — наблюдения и аналитические данные;
- `excerpts_langfuse-postgres-data` — проекты, пользователи и настройки;
- `excerpts_langfuse-minio-data` — исходные события/объекты S3;
- `excerpts_langfuse-redis-data` — очередь обработки;
- `excerpts_langfuse-clickhouse-logs` — журналы ClickHouse.

Удаление/пересоздание контейнера или перенос исходников не удаляют named volumes.
`docker compose down` сохраняет их. `docker compose down -v`, удаление томов,
сброс Docker Desktop или переход на другой Docker daemon без резервной копии
могут удалить доступ к данным. JSON в этой папке остаётся читаемым без Langfuse,
но это выборочная выгрузка, не полный backup сервера.

Просмотр UI: <http://localhost:3000>, проект `file-organizer`, раздел Traces/Sessions.
Логин задаётся `LF_USER_EMAIL`, пароль `LF_USER_PASSWORD` в `lab1/.env`.
Ключи API не включены в отчёт.

Повторная выгрузка из `lab1`:

```powershell
uv run --frozen python lab1_report/scripts/export_langfuse.py --trace-id f577fb19a34201231d8f117eb926a041 --output lab1_report/traces/historical/search.json
```

Для полной трассы исключительно синтетической коллекции можно указать
`--session-id SESSION_ID --include-io --output PATH`. Скрипт читает ключи из
окружения/`.env` агента и заменяет известные значения секретов на маркеры.
Это не обезличивает произвольный текст документов: проверяйте артефакт перед публикацией.
