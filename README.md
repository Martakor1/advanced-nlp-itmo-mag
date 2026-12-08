# Агент file_organizer и mcp_elastic: организация файлов и индекс выдержек

Интерактивный помощник читает TXT/Markdown из `workspace/input`, предлагает темы,
действительно перемещает документы в `workspace/data` и ведёт `catalog.json`.
По отдельной просьбе выбирает точные выдержки и записывает их в Elasticsearch
через собственный MCP-сервер. Индексация и организация независимы.

**[Материалы сдачи первой лабораторной работы тут](lab1_report/README.md)**: исходные данные, полученная коллекция,
каталог, экспорт индекса, диалог, трассы, схемы и результаты проверок.
[Текст задания](lab1_report/assignment.html) сохранён вместе с материалами.

Документация компонентов есть в [README агента File Organizer](file_organizer/README.md) и [README MCP-сервера Elasticsearch](elastic-mcp/README.md).

Итоговый реальный прогон: 9 реплик одной CLI-сессии, 14 документов, 3 документа
и 8 выдержек в Elasticsearch; независимая проверка — 34/34. Пройдены 121 тест
агента и 27 MCP (148 всего), Ruff. Подтверждения и границы проверки —
в [материалах сдачи](lab1_report/README.md).

## Установка

Нужны Python 3.12–3.13, [uv](https://docs.astral.sh/uv/) и Docker Desktop
с Linux containers. Все команды ниже выполняются из папки `lab1`.
Два Python-пакета объединены в uv workspace, `.venv` и `uv.lock` общие.
После переноса проекта восстановите окружение из lock-файла;
копировать `.venv` на другой компьютер не требуется.

```powershell
uv sync --frozen --link-mode copy

# Только если файлов ещё нет — не заменяйте существующие секреты:
Copy-Item file_organizer/.env.example file_organizer/.env
Copy-Item elastic-mcp/.env.example elastic-mcp/.env
uv run --frozen python scripts/setup_langfuse_env_files.py
```

В `file_organizer/.env` задайте `OPENAI_API_KEY`. По умолчанию используется
`gpt-4.1-mini`, температура 0; для совместимого провайдера есть `OPENAI_BASE_URL`.
Нужен API провайдера с поддержкой tool calling. `--frozen` запрещает автоматическое
обновление lock-файла: версии устанавливаются из сохранённого согласованного набора.

| Файл настроек | Назначение |
| --- | --- |
| `file_organizer/.env` | LLM, workspace, MCP-клиент, Langfuse SDK |
| `elastic-mcp/.env` | Elasticsearch и MCP-сервер |
| `.env` | Пароли и ключи Compose/Langfuse |

```dotenv
# file_organizer/.env
WORKSPACE_ROOT=workspace
ELASTICSEARCH_ENABLED=true
MCP_TRANSPORT=streamable_http
MCP_URL=http://127.0.0.1:8000/mcp
ELASTICSEARCH_INDEX=lab1-excerpts
NO_PROXY=localhost,127.0.0.1
```

```dotenv
# elastic-mcp/.env
ES_URL=http://127.0.0.1:9200
ES_INDEX=lab1-excerpts
MCP_TRANSPORT=streamable-http
```

Имена `ELASTICSEARCH_INDEX` и `ES_INDEX` должны совпадать, включая alias.
Переменные окружения приоритетнее `.env`. Относительный `WORKSPACE_ROOT`
разрешается от `lab1`, независимо от cwd.

## Запуск

```powershell
docker compose up -d --build --wait --wait-timeout 300

# Явно создать индекс со схемой; существующий индекс команда не меняет:
uv run --frozen python scripts/create_index.py

# В новой/пустой workspace создать исходные 12 учебных файлов:
uv run --frozen python lab1_report/scripts/report_fixture.py prepare --workspace workspace

# Проверить tools и MCP без обращения к LLM:
uv run --frozen file-organizer --check

# Обязательный режим работы — интерактивный CLI:
uv run --frozen file-organizer
```

Если в `workspace` уже есть документы, используйте отдельную новую папку:
`prepare --workspace demo_workspace`, затем `$env:WORKSPACE_ROOT='demo_workspace'`.
Подготовка отказывается перезаписывать непустую папку. Личная рабочая коллекция
не включается в Git; учебные исходники и результат сохранены в отчёте.

Elasticsearch включён по умолчанию. При недоступном MCP агент сообщает об ошибке,
продолжает файловую работу и поддерживает `/reconnect`.
Для запуска без него: `uv run --frozen file-organizer --without-elastic`.
`--check` при недоступном MCP завершается с ошибкой.
Команды CLI: `/help`, `/tools`, `/reset`, `/reconnect`, `/exit`.

История живёт в памяти одной сессии, на диск для восстановления не сохраняется.
Новые файлы обнаруживаются новым `ls` по просьбе пользователя, watcher отсутствует.

## Демонстрация

Попросите изучить input, предложить структуру, организовать документы, показать
папку и перенести выбранный документ. Для `ambiguous.md` задайте тему явно;
пустой файл сохраните с пояснением. `recipe.txt` содержит конспект поиска:
категорию нужно определять по содержанию. Оба разных `note.md` должны сохраниться.

Попросите выбрать полезные выдержки из `search.md`, `search_project.md` и
`backups.md`, сохранить через MCP, найти «инвертированный индекс BM25» и открыть
исходник. Повторная запись тех же диапазонов не создаёт дубли.
Перенос индексированного файла должен вызывать синхронизацию пути без повторной
нарезки выдержек.

Не закрывая CLI, во втором терминале добавьте подготовленные файлы:

```powershell
uv run --frozen python lab1_report/scripts/report_fixture.py arrive --workspace workspace
```

В исходной сессии: «Я добавил файлы, разбери новые».
[Автоматизированное воспроизведение](lab1_report/README.md) использует настоящий
CLI, LLM и MCP, подставляя только ввод пользователя.

## Архитектура и граф

```text
file_organizer/src/file_organizer/
  core/          FileOrganizerAgent, LangGraphAgentConversation, Settings, модели
  usecase/       ChatSession: время жизни диалоговой сессии
  adapter/cli/   входная точка file-organizer
  adapter/llm/   создание ChatOpenAI
  adapter/tool/  файловые tools, skills, Elastic-обёртки и backend
  adapter/observability/  Langfuse callback для всего графа
  skills/        organize-files/SKILL.md, index-excerpts/SKILL.md
elastic-mcp/src/elastic_mcp/
  core/          Excerpt, входные DTO, проверки
  usecase/       ExcerptsUseCase
  adapter/in_/   FastMCP server
  adapter/out/   AsyncElasticsearch repository, настройки, JSON-схема
```

CLI создаёт `FileOrganizerAgent`, вызывает асинхронный `initialize`, затем `ask`.
Агент владеет моделью, backend, tools и разговором. `ChatSession` назначает
постоянный session_id; `LangGraphAgentConversation` запускает готовый
`langchain.agents.create_agent`. Собственных узлов/рёбер/цикла ReAct нет.
Это упрощённое разделение по слоям: композиция в core знает конкретные адаптеры.
Два проекта не импортируют код друг друга; связь проходит по MCP.

```mermaid
flowchart LR
  START([start]) --> model
  model -->|tool_calls| tools
  tools -->|ToolMessage| model
  model -->|ответ без tool_calls| END([end])
```

![Схема компонентов](lab1_report/graphs/components.svg)

На ход передаётся только новый `HumanMessage`. `InMemorySaver` восстанавливает
историю по `thread_id`, готовый граф добавляет ответы модели и пары call/result.
Клиент не добавляет прежнюю историю повторно. После tools управление возвращается
модели, ответ без tool calls завершает ход.
Реальный экспорт графа и схема компонентов: [graphs](lab1_report/graphs/README.md).

## Инструменты и skills

`FilesystemTools` предоставляет `cat`, `head`, `tail`, `grep`, `ls`, `write` и `move`.
Восьмой инструмент, `web_fetch`, регистрирует `WebFetcherTool`. Файловый backend
разрешает пути и symlink и проверяет принадлежность workspace. Выход за её пределы
запрещён, shell модели не выдаётся.
`move` перемещает файл, создаёт родителей, отклоняет конфликт и сохраняет байты.
В приложении ему передан `JsonCatalogBackend`: инструмент сам создаёт/обновляет
запись каталога и возвращает `document` и `catalog_updated=true`.
`write` создаёт служебные артефакты и каталог; существующие пользовательские
документы защищены от перезаписи.

Ещё доступны `generate_document_id_tool`, `make_excerpt`, `load_skill` и три явные
обёртки: `elastic_upsert_excerpts`, `elastic_search_excerpts`,
`elastic_sync_document_path`. MCP discovery проверяет удалённые операции;
обёртка проверяет источник и каталог перед MCP-записью.

Результат собственных tools: `{"ok": true, "data": {...}, "error": null}` либо
`{"ok": false, "data": ..., "error": {"code": "...", "message": "..."}}`.
Ошибки аргументов, чтения, конфликтов, HTTP и таймаутов становятся наблюдениями.
[Схемы и описания всех 14 tools](lab1_report/graphs/tool_catalog.json).

Навыки `organize-files` и `index-excerpts` содержат YAML name, description
и процедуру в SKILL.md. В начальном промпте только метаданные;
полная процедура загружается по выбору модели через `load_skill`.
Дефисы в именах соответствуют формату навыков; в задании те же процессы названы
`organize_files` и `index_excerpts`.

## Контракт данных для лабораторной № 3

Каталог — UTF-8 JSON-массив объектов в `workspace/catalog.json`:

| Поле документа | Смысл |
| --- | --- |
| `document_id` | UUID4, назначается Python при первом move; имя/путь в идентичность не входят |
| `original_path` | Первоначальный путь относительно workspace, обычно `input/...` |
| `current_path` | Текущий относительный путь `data/...` |
| `title`, `category` | Название и смысловая тема; обычный перенос их не меняет |
| `content_hash` | SHA-256 исходных UTF-8 байтов, 64 hex-символа |
| `indexing_status` | `not_indexed`, `indexed`, `pending_sync` либо `error` |
| `note` | Пояснение, например о пустом файле или ошибке |

При обычной организации каталог ведёт `move` через `JsonCatalogBackend`:
для нового документа Python назначает UUID4, SHA-256, исходный путь, title по
первой непустой строке/заголовку и category по первой папке после data.
Пустые файлы получают непустой title по имени и пояснение в note, но не индексируются.
Модель выбирает папку по прочитанному содержанию, проверяет возвращённый document
и не генерирует UUID/полный JSON вручную после move. При последующем переносе сохраняются
UUID, original_path, title, category и hash. Первоначальная category обычно совпадает
с тематической папкой; при обычном переносе тема сохраняется, даже если папка
теперь называется иначе. `not_indexed` означает отсутствие подтверждённой
индексации, а не неудачный перенос. `pending_sync` означает: файл уже перемещён,
пути его существующих выдержек в Elasticsearch ещё не подтверждены.
После успешного MCP-upsert Python немедленно ставит `indexed`; ошибка записи
ставит `error`. После переноса индексированного файла агент вызывает
`elastic_sync_document_path`: обёртка проверяет реальный файл и hash, до обращения
к MCP сама сохраняет новый путь и `pending_sync`, после подтверждённого matched>0
ставит `indexed`. Ошибка MCP или отсутствие ожидаемых записей оставляют `pending_sync`
с причиной. Если инструмент недоступен целиком, новый путь и pending_sync уже
сохранены move. Сам `move` MCP-sync не вызывает.
Локальная ошибка проверки файла/хеша возникает до записи pending_sync и до MCP;
её нужно исправить, сохраняя прежний UUID.
Это не распределённая транзакция: физическое перемещение, запись JSON и MCP —
отдельные действия. При ошибке JSON после переноса возвращаются `moved=true`,
`catalog_updated=false` и подготовленная запись; нельзя повторять уже выполненный
move или терять назначенный UUID. Между move и вызовом sync остаётся граница;
при сетевом сбое повторяют синхронизацию с тем же UUID.

Запись Elasticsearch содержит `excerpt_id, document_id, current_path, title,
category, text, start_line, end_line, content_hash, indexed_at` и `summary`.
`excerpt.document_id` ссылается на каталог. Строки с 1, обе границы включены;
text — точные исходные строки с сохранением LF/CRLF, summary — пояснение.
Hash относится ко всему исходному файлу. Сервер назначает indexed_at в UTC.
`excerpt_id` = SHA-256 от Python `json.dumps([document_id, content_hash,
start_line, end_line])`, тот же ключ используется как `_id` Elasticsearch.
Повторная запись той же версии/диапазонов использует те же ключи.

Модель выбирает смысловые диапазоны после чтения файла. `make_excerpt` вырезает
строки и проверяет длину. В `elastic_upsert_excerpts` модель передаёт метаданные
и диапазоны; Python повторно читает файл, проверяет hash/подготовленные диапазоны
и формирует точный текст для MCP. title и category должны точно совпадать с
каталогом; `catalog_metadata_mismatch` отклоняется до MCP. Все выдержки передаются одним
вызовом: сервер заменяет его прежний набор после успешного bulk.
После переноса достаточно `elastic_sync_document_path`, новые выдержки не нужны.
Поиск BM25 возвращает текст, путь, UUID, строки и score; default limit 3, max 10.

Схема: [v1.json](elastic-mcp/src/elastic_mcp/adapter/out/index_schema/v1.json).
MCP-сервер явно не создаёт индекс и не применяет миграции. Автосоздание самим
Elasticsearch зависит от настройки `action.auto_create_index` и не применяет
поставляемую JSON-схему.
Оператор создаёт его отдельной командой `scripts/create_index.py`.
Сохранённые восемь выдержек можно восстановить без LLM командой
`uv run --frozen python lab1_report/scripts/restore_index.py --index lab1-excerpts-restored`.
Она отказывается менять существующий индекс; сначала проверьте исходные файлы
командой verify из [материалов сдачи](lab1_report/README.md).
Обработка изменяемого содержимого, embeddings и навигация L0/L1/L2 в эту
лабораторную не входят.

## Лимиты и трассировка

| Параметр | По умолчанию |
| --- | --- |
| Исходный TXT/MD | 20 480 байт |
| Ответ файлового tool | 12 000 символов, признак усечения |
| ls / grep | 200 записей / максимум 200 совпадений |
| Выдержка / число на документ | 4 000 символов / 20 |
| summary | 500 символов |
| Ход / граф | 600 секунд / 300 шагов |
| LLM-вызов / выходные токены | 60 секунд / 4096 |
| MCP discovery / операция | 15 / 20 секунд |
| web_fetch | 15 секунд, 65 536 байт |

Лимит шагов считает проходы model/tools, а не документы. При таймауте или
исчерпании лимита CLI сообщает ошибку и сбрасывает прерванную историю;
выполненные дисковые/MCP-операции сохраняются, автоматического повтора нет.

Langfuse подключён одним callback к графу, дочерние model/tools наследуют его;
session_id передаётся в metadata. Локальный UI: <http://localhost:3000>.
Логин и пароль — `LF_USER_EMAIL`, `LF_USER_PASSWORD` в корневом `.env`.
`setup_langfuse_env_files.py` сохраняет существующие непустые секреты. Повторно генерировать
ключи для уже созданных томов не требуется. Трассы могут содержать тексты документов.
Исторические метаданные экспортированы отдельно от UI. Состояние основного
учебного прогона и доступные артефакты перечислены в README отчёта.

Compose включает Elasticsearch 9.2.0, MCP, Langfuse web/worker 4.94.0,
PostgreSQL, ClickHouse, Redis и MinIO. Порты 9200/8000/3000/9090 опубликованы
только на 127.0.0.1. ES без авторизации используется для локальной учебной работы.
Агент в контейнере: `docker compose run --rm --build agent` (профиль cli).
В контейнере workspace смонтирована, сетевые имена сервисов заданы Compose.

Трассы хранятся в named volumes ClickHouse/PostgreSQL/MinIO и очереди Redis.
На том же Docker-хосте пересоздание контейнера или перенос исходников их сохраняет,
если используются прежние named volumes. Копирование репозитория на другой
компьютер само по себе данные Docker не переносит.
Остановка: `docker compose down`; `down -v` удалит тома.
JSON-экспорт отчёта читается без поднятого Langfuse.

## Проверки

```powershell
uv run --frozen pytest -c file_organizer/pyproject.toml file_organizer/tests -q
uv run --frozen pytest -c elastic-mcp/pyproject.toml elastic-mcp/tests -q
uv run --frozen ruff check --config file_organizer/pyproject.toml file_organizer/src file_organizer/tests file_organizer/scripts
uv run --frozen ruff check --config elastic-mcp/pyproject.toml elastic-mcp/src elastic-mcp/tests elastic-mcp/scripts
```

Фактические результаты и границы проверки: [lab1_report](lab1_report/README.md).
Подробности: [агент](file_organizer/README.md), [MCP-сервер](elastic-mcp/README.md).

Руководства: [create_agent](https://docs.langchain.com/oss/python/langchain/agents),
[LangGraph quickstart](https://docs.langchain.com/oss/python/langgraph/quickstart),
[Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api),
[MCP SDK](https://py.sdk.modelcontextprotocol.io/v1/),
[AsyncElasticsearch](https://www.elastic.co/docs/reference/elasticsearch/clients/python/async),
[Langfuse](https://langfuse.com/self-hosting/deployment/docker-compose).
