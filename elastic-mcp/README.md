# Elasticsearch excerpts MCP

Независимый Python-проект без импортов из пакета агента. Минимальная гексагональная
архитектура: `core` — контракты/проверки, `usecase` — операции,
`adapter/in_` — MCP-сервер, `adapter/out` — Elasticsearch и конфигурация.
Usecase напрямую использует ElasticRepository, отдельного порта нет.
Имя `in_` выбрано потому, что `in` — ключевое слово Python.
LLM, LangGraph и файлового доступа на сервере нет.

Общая установка, подготовка индекса и запуск агента описаны в
[README лабораторной](../README.md). Исходные данные, каталог, выгрузка выдержек
и проверочные трассы находятся в [lab1_report](../lab1_report/README.md).

Elasticsearch подключён через официальный `elasticsearch[async]==9.2.0`:
`AsyncElasticsearch` и `async_bulk`. Один клиент обслуживает процесс сервера,
его пул соединений закрывается в finally при завершении HTTP/stdio транспорта.
Сетевые и bulk-повторы отключены; после ошибки повторяется тот же payload.
Ошибки частичной записи не запускают удаление прежних выдержек.

## Запуск

Compose находится в корне lab1. Из этой папки при работающем Docker Desktop:

```powershell
docker compose -f ../compose.yaml up -d --build --wait
docker compose -f ../compose.yaml logs -f mcp
```

Общий Compose включает Elasticsearch, MCP, Langfuse и его хранилища;
интерактивный agent вынесен в необязательный профиль cli. Elasticsearch 9.2.0
хранит данные в named volume; MCP отвечает на `http://127.0.0.1:8000/mcp`.
`http://127.0.0.1:8000/health` проверяет только жизнь процесса MCP.
ES доступен на `http://127.0.0.1:9200`. Порты опубликованы только на loopback;
авторизация ES отключена исключительно для локальной лабораторной.
Для удалённого размещения нужны TLS и аутентификация обоих сервисов.

```powershell
docker compose -f ../compose.yaml down
# Данные сохраняются. Не используйте down -v, если их нужно оставить.
```

Альтернатива: ES в Docker, сервер на хосте:

```powershell
docker compose -f ../compose.yaml up -d elasticsearch --wait
uv sync --project .. --frozen
Copy-Item .env.example .env
uv run --project .. --frozen elastic-mcp
```

Зависимости заданы в pyproject.toml компонента, общий lock находится в `../uv.lock`.
Локальное окружение общее с агентом — `../.venv`; настройка workspace — `../pyproject.toml`.
Версии образов зафиксированы в Dockerfile и общем compose.yaml.
Сохраняем совместимую ветку MCP SDK 1.30.0; это не переход на SDK v2.

## Подключение lab1

В `lab1/file_organizer/.env` (сам .env не коммитится):

```dotenv
ELASTICSEARCH_ENABLED=true
MCP_TRANSPORT=streamable_http
MCP_URL=http://127.0.0.1:8000/mcp
ELASTICSEARCH_INDEX=lab1-excerpts
NO_PROXY=localhost,127.0.0.1
```

```powershell
cd ../file_organizer
uv run --project .. --frozen file-organizer --check
uv run --project .. --frozen file-organizer
```

Клиент выполняет MCP `list_tools` и проверяет наличие обязательных операций.
Обнаруженные tools остаются транспортными объектами внутри адаптера; модель
получает три явные обёртки `elastic_upsert_excerpts`, `elastic_search_excerpts`
и `elastic_sync_document_path`, выполняющие локальные проверки перед MCP-вызовом.
На сервере
индекс задаётся только через `ES_INDEX`, агент не может выбрать другой индекс.
В lab1 `ELASTICSEARCH_INDEX` должен совпадать с серверной настройкой.
В Compose ES_URL — `http://elasticsearch:9200`, на хосте — `http://127.0.0.1:9200`.
Если используется HTTP proxy, добавьте localhost/127.0.0.1 в существующий NO_PROXY,
сохранив остальные исключения. Иначе proxy может перехватывать локальные MCP-запросы.
Сервер читает собственный `.env` при локальном запуске; общий Compose читает
`elastic-mcp/.env`, переопределяя сетевой адрес ES и адрес прослушивания контейнера.
Внешнему ES можно передать полный ES_AUTHORIZATION через окружение.

## Tools

- `upsert_excerpts(document)` — полный снимок выбранных выдержек ОДНОГО документа.
  После успешного bulk удаляет прежние диапазоны/версии этого document_id.
  При частичной ошибке сообщает MCP isError, старые записи не удаляет до успешной
  записи новых. Операция не является транзакцией: повторите ТОТ ЖЕ payload.
- `search_excerpts(query, limit=3)` — BM25 по `text` и `summary`, максимум 10
  результатов и около 10 000 символов JSON; выдержки не обрезаются, возвращается
  `truncated`, если часть выбранных результатов не вошла.
- `sync_document_path(document_id, current_path)` — обновляет все пути UUID.
  `matched=0` не подтверждает синхронизацию ранее индексированного документа.

Формат document:

```json
{
  "document_id": "6623be53-7a2c-4cfa-9d6a-4f987f686efb",
  "current_path": "data/courses/search.md",
  "title": "Индекс и поиск",
  "category": "courses",
  "content_hash": "sha256 исходных UTF-8 байтов, 64 hex-символа",
  "excerpts": [{
    "start_line": 1,
    "end_line": 2,
    "text": "Индекс хранит термы.\nПоиск использует BM25.\n",
    "summary": "Индекс и ранжирование"
  }]
}
```

UUID берётся из постоянного клиентского каталога. Путь не является UUID.
Нумерация с 1, конец включён, сохраняются LF/CRLF. Полный текст исходника не
передаётся. Сервер проверяет формат UUID, пути и SHA-256, положительность и порядок
границ строк, отсутствие повторяющихся диапазонов и ограничения длины полей.
Сверка хеша с UTF-8 байтами файла и совпадения цитат с реальными строками —
ответственность клиента. В агенте это делает `ElasticTools` перед MCP-вызовом.
Лимиты сервера: до 20 непустых выдержек, выдержка <=4000 символов, summary <=500.
Локальная обёртка агента дополнительно ограничивает исходный файл 20 КиБ и отклоняет
пустые файлы. `_id` — SHA-256 JSON-массива
`[document_id, content_hash, start_line, end_line]`, путь в ключ не входит.
Сервер хранит выбранные выдержки и метаданные.
Запись `core/excerpt.py:Excerpt` содержит обязательные поля из раздела 06 lab-1:
excerpt_id, document_id, current_path, title, category, text, start_line, end_line,
content_hash, indexed_at. summary — дополнение. excerpt_id совпадает с Elasticsearch
_id, а indexed_at назначает сервер в UTC. `ExcerptCoreView` — входной диапазон,
`UpsertExcerptsRequest` — запрос записи полного набора выдержек одной версии.
Обработчик MCP преобразует запрос через `UpsertExcerptsRequest.to_model()`
в `list[Excerpt]`. Входной DTO проверяет структуру запроса; преобразование
формирует устойчивые ID и время индексации. Use case и репозиторий принимают
доменные Excerpt, без зависимости от MCP-запроса. Репозиторий сериализует их
для Elasticsearch. Один вызов заменяет набор одного документа/версии;
пустые наборы, дубли ID и смешанные метаданные отклоняются до записи.

Один процесс/одна реплика MCP: изменения сериализуются asyncio.Lock. Для нескольких
реплик потребуются распределённая координация или контроль версий. Во время
незавершённой замены поиск может видеть частичный результат; клиент подтверждает
успех только после успешного ответа. Bulk использует refresh=wait_for.

## Проверки

Актуальные результаты и границы проверки: [lab1_report](../lab1_report/README.md).
[VERIFICATION.md](VERIFICATION.md) относится к более раннему прогону сервера.

```powershell
uv run --project .. --frozen pytest -q
uv run --project .. --frozen ruff check src tests scripts
# Реальный ES + реальный MCP, LLM и API-ключ не нужны:
uv run --project .. --frozen python scripts/demo.py
```

Demo записывает три синтетических документа с постоянными UUID, повторяет запись,
ищет индекс/BM25, меняет путь и проверяет результат. Демонстрация изменяет только
свои документы в учебном индексе, её можно повторять. Она проверяет транспорт
MCP/Elasticsearch без LLM, не создаёт исходные файлы или каталог и потому сама
по себе не заменяет полный сценарий работы организатора из lab1_report.

Сервер не ведёт локальный каталог пользователя и не переносит файлы. Клиенту
необходимо сохранять document_id, выбранный payload и состояние pending_sync
до сетевых операций, а после переноса подтверждать синхронизацию через MCP.
В агенте вызов синхронизации после move задаётся инструкциями LLM. Обёртка
`elastic_sync_document_path` проверяет файл/hash и до MCP сама сохраняет новый
current_path и pending_sync; после подтверждённого matched>0 — indexed,
при ошибке — pending_sync с причиной. После успешного upsert соответствующая
обёртка автоматически сохраняет indexed. В агентском приложении move тоже ведёт
локальный каталог через JsonCatalogBackend: новые записи получают UUID/hash,
при переносе индексированного файла сразу сохраняется pending_sync.
MCP при этом вызывается только отдельным sync-tool по решению модели.
Общей транзакции диска, каталога и Elasticsearch нет.
Независимый сервер проверяет структуру переданных фрагментов и метаданных,
создаёт устойчивые ключи записей и выполняет сетевые операции;
он не может гарантировать, что клиент всегда вызовет синхронизацию после move.

## Документация

- [MCP Python SDK v1](https://py.sdk.modelcontextprotocol.io/v1/)
- [LangChain MCP](https://docs.langchain.com/oss/python/langchain/mcp)
- [Elasticsearch Bulk](https://www.elastic.co/docs/api/elasticsearch/operation/operation-bulk)
- [Update by query](https://www.elastic.co/docs/api/elasticsearch/operation/operation-update-by-query)

## Схема индекса

Схема хранится отдельно от репозитория в `adapter/out/index_schema/v1.json`
и доступна как ресурс Python-пакета. MCP-сервер не создаёт индекс и не проверяет
его mapping — ни при запуске, ни при обработке запросов. Индекс с нужной схемой
подготавливается отдельно. Возможность автоматического создания при записи
определяется настройкой Elasticsearch action.auto_create_index; JSON-схема
при таком создании сервером не применяется.

Команды подготовки учебного индекса с этой схемой и восстановления сохранённых
выдержек приведены в [общем README](../README.md) и
[материалах сдачи](../lab1_report/README.md). Существующий пользовательский индекс
для повторения демонстрации удалять не требуется: выберите отдельное имя
и укажите его одинаково в `ES_INDEX` сервера и `ELASTICSEARCH_INDEX` агента.

Имя индекса или существующего alias задаётся через `ES_INDEX` сервера;
`ELASTICSEARCH_INDEX` в lab1 должен указывать на то же имя.
