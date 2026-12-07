# Диалоговый организатор файлов

Готовый ReAct-агент `langchain.agents.create_agent`, работающий на LangGraph,
с восемью файловыми/HTTP tools, генерацией UUID, загрузкой skills и Elasticsearch tools через MCP
и интерактивным CLI. Узлы, переходы, reducer и цикл ReAct вручную не реализованы.
`create_agent` выбран по уточнению задания вместо устаревшего `create_react_agent`.

Полная подготовка окружения, Compose и учебного индекса описана в
[README лабораторной](../README.md), материалы сдачи — в
[lab1_report](../lab1_report/README.md). Независимый MCP-сервер
и Elasticsearch разворачиваются из соседнего проекта
[`elastic-mcp`](../elastic-mcp/README.md). Общий Compose находится в [корне lab1](../compose.yaml).
В MCP-проекте есть воспроизводимая
демонстрация записи/поиска трёх документов без LLM.
Доступные tools уже выполняют реальные файловые операции по просьбе в CLI.

**Запуск (PowerShell, Python 3.12 или 3.13)**

```powershell
cd lab1/file_organizer
uv sync --project .. --frozen --link-mode copy
Copy-Item .env.example .env
```

Заполните `OPENAI_API_KEY` в `.env`. Elasticsearch по умолчанию включён.
Адрес MCP-сервера задаётся в `MCP_URL`.
Если `.env` уже существует, редактируйте его, пропустив копирование.
Затем:

```powershell
uv run --project .. --frozen file-organizer --check
uv run --project .. --frozen file-organizer
```

`--frozen` использует существующий `uv.lock`, не обновляя его и не проверяя актуальность
относительно `pyproject.toml`. Для разработки можно использовать `uv run file-organizer`.

`--check` проверяет сборку tools без ключа и запросов LLM. MCP-обнаружение выполняется
только при включённом Elasticsearch. Обычный запуск подключает MCP и одиннадцать локальных tools.
Отключение: `--without-elastic` или `ELASTICSEARCH_ENABLED=false`.
Флаг `--with-elastic` сохранён для явного включения при отключении через окружение.
Флаги CLI имеют приоритет над окружением. Если MCP недоступен при обычном запуске,
CLI сообщает об этом и оставляет файловые tools доступными. `/reconnect` повторяет
подключение и сохраняет историю. В режиме `--check` ошибка подключения завершает проверку.
Примеры:

```powershell
uv run --project .. --frozen file-organizer --check
uv run --project .. --frozen file-organizer --without-elastic
```

Также доступен `uv run --project .. --frozen python -m file_organizer`.
`--env-file C:/path/to/.env` выбирает другой файл конфигурации.
Настройки из окружения имеют приоритет над `.env`.
Относительный `WORKSPACE_ROOT` всегда считается от `lab1`, независимо от cwd.

В CLI доступны `/help`, `/tools`, `/reset`, `/exit`, выход также по EOF/Ctrl+C.
Каждая реплика использует тот же `thread_id` и `InMemorySaver`, поэтому контекст
сохраняется до `/reset` или завершения процесса. При таймауте/ошибке выполнения
контекст сбрасывается, чтобы не продолжать незавершённый tool call.
Выполненные операции не откатываются и автоматически не повторяются.
Отмена ожидания не останавливает уже выполняющуюся синхронную ОС-операцию.

Пример сессии после настройки соединений:

```text
Вы> Посмотри input и расскажи, какие темы есть в документах.
Вы> Разложи прочитанные файлы по темам в data.
Вы> Что теперь находится в папке с проектами?
Вы> Я добавил файлы, разбери новые.
```

Новые файлы можно добавлять вручную в `workspace/input/` в той же CLI-сессии:
`ls` при каждом вызове заново читает файловую систему. Watcher не используется.

**Библиотечный граф и поток управления**

CLI создаёт `FileOrganizerAgent`, вызывает `initialize()`, затем передаёт каждую
реплику через `ask()` в `ChatSession` и `LangGraphAgentConversation.reply()`.
Фабрика `create_agent` возвращает уже скомпилированный граф. В нём модель выбирает
инструмент, библиотечный узел tools выполняет вызов и возвращает наблюдение модели.
Когда ответ модели больше не содержит tool calls, граф завершает текущую реплику.
Схема основного цикла:

```mermaid
flowchart LR
  start([START]) --> model[model: LLM]
  model -->|tool_calls| tools[tools: выполнение инструментов]
  tools -->|ToolMessage| model
  model -->|итоговый ответ| finish([END])
```

Фактическая схема, экспортированная через `graph.get_graph().draw_mermaid()`,
и разбор сохранённых трасс приведены в [материалах сдачи](../lab1_report/README.md).
Вызовы tools и переходы выполняет LangGraph, цикл чтения консольного ввода
не является собственным циклом ReAct.

В `ainvoke` передаётся только новый `HumanMessage`, а `InMemorySaver` восстанавливает
прошлое состояние по `configurable.thread_id`. Библиотека добавляет `AIMessage`
с tool calls и `ToolMessage` с соответствующим `tool_call_id` к списку messages.
Приложение не передаёт старую историю повторно. Один ID используется до `/reset`,
выхода или ошибки реплики; дискового восстановления истории нет.
300 шагов графа и общий таймаут 600 с ограничивают выполнение одной реплики;
они не равны числу файлов. Сетевые вызовы модели и MCP имеют отдельные таймауты.
После прерывания удаляется незавершённый поток памяти, но выполненные перемещения
и записи сохраняются. Следующий запрос должен заново проверить диск и каталог.

**Архитектура и границы**

```text
src/file_organizer/
  core/
    file_organizer_agent.py # FileOrganizerAgent: владелец компонентов и инициализация
    lang_graph_agent_conversation.py # LangGraphAgentConversation: граф, память, лимиты
    config.py         # Settings: настройки всего приложения и чтение окружения
    tool_result.py    # ToolResult: результат инструмента
    tool_error.py     # ToolError: структурированная ошибка инструмента
    conversation_error.py # ConversationError: ошибка выполнения диалога
    filesystem_error.py # FilesystemError: ошибка безопасного файлового доступа
    skill_metadata.py # SkillMetadata: имя и описание инструкции
  usecase/chat.py     # реплика диалога, идентификатор сессии, сброс контекста
  adapter/
    llm/
      openai_model_adapter.py # OpenAIModelAdapter: владелец ChatOpenAI
    observability/
      langfuse_tracing.py # LangfuseTracing: клиент и единый callback для графа
      tool_result_callback_handler.py # ошибки ToolResult в трассах
    tool/
      filesystem_backend/
        filesystem_backend.py # FilesystemBackend: безопасный I/O внутри workspace
        filesystem_operation.py # FilesystemOperation: блокировка и преобразование ошибок
        json_catalog_backend.py # JsonCatalogBackend: проверка каталога и статус индексации
      elastic_backend/
        elastic_mcp.py # list_tools, проверка нужных операций и MCP-вызовы
        excerpt_backend.py # ExcerptBackend: точные строки и проверка версии файла
        excerpt_input.py # типизированный вход выбранной выдержки
        upsert_excerpts_document.py # типизированный вход document для записи
      filesystem_tools.py # FilesystemTools: восемь методов, зарегистрированных как tools
      elastic_tools.py # ElasticTools: три явные обёртки над MCP
      skill_tools.py # SkillTools: каталог метаданных и загрузка полного SKILL.md
      web_fetcher_tool.py # WebFetcherTool: ограниченное HTTP-чтение
    cli/
      main.py         # входящий CLI-адаптер и точка входа консольной команды
  skills/
    organize-files/SKILL.md # организация файлов и ведение каталога
    index-excerpts/SKILL.md # выдержки в Elasticsearch и синхронизация путей
```

`core/lang_graph_agent_conversation.py` собирает граф, не импортируя адаптеры.
`core/file_organizer_agent.py` владеет конкретными адаптерами и инициализирует их.
`ChatSession` управляет историей через `LangGraphAgentConversation`.
Файловые/HTTP tools используют `FilesystemBackend` и `WebFetcherTool` напрямую.
Папка `port` пока содержит только маркер пакета: отдельные интерфейсы портов
в текущей версии не используются.
`FilesystemBackend` возвращает исходный текст, метаданные и результаты I/O,
а при ошибке поднимает `FilesystemError`. Он проверяет пути и symlink, размер файла,
защищает оригиналы и выполняет запись/перемещение под общей блокировкой.
В нём нет методов cat/head/tail/grep/ls и формирования `ToolResult`.
В `FilesystemTools` публичные методы экземпляра `cat`, `head`, `tail`, `grep`,
`ls`, `write`, `move`, `web_fetch` используют backend, HTTP-адаптер и лимиты из `self`.
Конструктор один раз регистрирует связанные методы через `tool(self.cat, parse_docstring=True)`
и аналогичные вызовы для остальных методов.
Docstring функции становится описанием инструмента, аннотации — схемой аргументов.
Вспомогательные методы `_observe`, `_text_result`, `_iter_files`
и `_handle_validation_error` находятся в том же классе и не предоставляются модели.
Лимиты выдачи передаются в tools,
лимит размера файла — в backend. Блокировка группирует вызовы одного инструмента;
она не откатывает уже выполненные изменения.
`WebFetcherTool` отвечает за HTTP: URL, статус, перенаправления, MIME, таймаут
и максимальный размер тела в байтах. Общую обрезку текста для LLM выполняет
`FilesystemTools.web_fetch` через `MAX_OUTPUT_CHARS`; у fetcher отдельного символьного лимита нет.
LLM-провайдер и Elasticsearch изолированы в адаптерах; управление агентом находится в `core`.

`FileOrganizerAgent` хранит `file_system_backend`, `catalog_backend`, `toolkit`, `web`, `elastic`,
`local_tools`, `elastic_tools`, `tools`, `llm`, `conversation` и `session` как поля.
Конструктор сохраняет настройки без файловых и сетевых операций. Явный
`await initialize()` инициализирует компоненты; повторный вызов переиспользует их.
`initialize(with_conversation=False)` проверяет tools/MCP без модели и API-ключа.
После такой проверки можно вызвать обычный `initialize()`, чтобы добавить диалог.
CLI вызывает `ask()` и `reset()` владельца; сессией управляет `ChatSession`,
а готовым циклом ReAct — `LangGraphAgentConversation`.

В `FileOrganizerAgent` объявлен инструмент `generate_document_id_tool` без аргументов.
Он создаёт `str(uuid4())` и возвращает `document_id` в стандартном `ToolResult`.
При обычной организации он не вызывается: UUID назначает `JsonCatalogBackend`
внутри `move`. Генератор оставлен для ручных служебных операций.
Для существующего документа ID берётся из каталога; имя файла от UUID не зависит.
Сам инструмент генерации каталог не изменяет.

**Skills и загрузка по необходимости**

В пакет включены два skills с YAML frontmatter (`name`, `description`) и процедурой:

- [organize-files](src/file_organizer/skills/organize-files/SKILL.md): актуальный осмотр
  input, чтение содержимого, выбор тем, уточнения, настоящий move и обновление каталога.
- [index-excerpts](src/file_organizer/skills/index-excerpts/SKILL.md): выбор точных цитат,
  метаданные, запись и поиск через MCP в Elasticsearch, проверка источников и путей.

При инициализации `SkillTools` читает только frontmatter. `FileOrganizerAgent`
передаёт эти метаданные в `LangGraphAgentConversation`; начальный системный промпт
содержит каталог имён и описаний, но не полный текст процедур. По подходящему
запросу агент вызывает `load_skill(name="organize-files")` или
`load_skill(name="index-excerpts")`. Полный `SKILL.md` приходит как результат tool
и остаётся в истории текущей CLI-сессии. После `/reset` skill загружается снова,
когда понадобится. Переподключение MCP сохраняет каталог skills и историю.

Загрузчик принимает только два известных имени и читает ресурсы Python-пакета.
Пользователь не передаёт ему произвольный путь. Skills входят в исходники и образ
агента, отдельно устанавливать их или копировать в workspace не требуется.
Полный текст не усекается: при превышении 12 000 символов возвращается ошибка.
Всего доступно 11 локальных tools (8 файловых/HTTP, UUID, make_excerpt и load_skill), с MCP — 14.

**Статусы Elasticsearch и синхронизация**

`indexing_status` в каталоге описывает состояние выдержек в Elasticsearch:

| Статус | Значение |
| --- | --- |
| `not_indexed` | Выдержки ещё не были успешно записаны; начальное состояние документа. |
| `indexed` | Запись подтверждена, пути выдержек соответствуют локальному файлу. |
| `pending_sync` | Файл уже перенесён, поле current_path его выдержек нужно обновить. |
| `error` | Индексация завершилась ошибкой; причина сохраняется в note. |

Например, после `data/projects/search.md → data/courses/search.md` Elasticsearch
может продолжать возвращать старый путь. Агент вызывает `elastic_sync_document_path`
с прежним UUID и новым путём. Обёртка проверяет файл и его хеш, до вызова MCP сама
сохраняет новый `current_path` и `pending_sync` в каталоге.
Эта операция обновляет `current_path` всех выдержек документа, а файл и текст цитат
не меняет. После подтверждения того же UUID/пути и `matched>0` обёртка сама сохраняет
`indexed` и очищает `note`. Отдельный `write` после успешного sync не требуется.
При ошибке MCP или `matched=0` для ожидаемых записей остаётся `pending_sync` с `note`;
перемещение не откатывается. Повтор синхронизации не перемещает файл и не создаёт UUID.
У документа `not_indexed` выдержек ещё нет, поэтому синхронизация путей ему не нужна.
При организации и переносе каталог автоматически обновляет `move`, получающий
`JsonCatalogBackend` при инициализации агента. Новая запись содержит UUID4,
original_path, hash, непустой title по первой строке/заголовку (или имени пустого файла),
category по первой тематической папке назначения и not_indexed. Прежняя запись
сохраняет UUID/hash/original_path/title/category; indexed при переносе становится
pending_sync. Инструмент возвращает полную запись `document` и `catalog_updated=true`.
После обычного move не нужны генерация UUID и отдельный write каталога.
После записи выдержек статус автоматически сохраняет `elastic_upsert_excerpts`;
при синхронизации индексированного документа — `elastic_sync_document_path`.
Если этот инструмент вообще недоступен, новый путь и pending_sync уже сохранены
move. Сам move не вызывает MCP: модель должна вызвать синхронизацию после переноса.
Сначала проверяются каталог, исходный hash, уникальность и размер будущего JSON;
после реального перемещения сохраняется каталог. Общей атомарной транзакции нет.
Если последняя запись не удалась, ошибка содержит moved=true, catalog_updated=false
и подготовленный document/UUID. При восстановлении учитывают, что файл уже перемещён.
В отдельном `FilesystemTools` без необязательного catalog_backend остаётся низкоуровневый
move без каталога; интерактивное приложение всегда подключает этот backend.

`OpenAIModelAdapter` хранит настройки провайдера и лениво создаёт одну модель
через `create_model()`. Повторный вызов возвращает ту же модель. Агент использует
этот адаптер, а `LangGraphAgentConversation` получает готовый `BaseChatModel`.
Настройки всего приложения находятся в `core/config.py`; адаптеры используют их.

```python
from file_organizer.core.config import Settings
from file_organizer.core.file_organizer_agent import FileOrganizerAgent

async def main():
    agent = FileOrganizerAgent(Settings.from_env())
    try:
        await agent.initialize()
        print(await agent.ask("Посмотри input"))
        print(await agent.ask("Какие темы ты обнаружил?"))
    finally:
        await agent.close()
```

Экземпляры tools создаются во время инициализации процесса и остаются полями агента.
MCP-tools невозможно обнаружить заранее без обращения к серверу.
Состояние файлов при этом читается заново при каждом вызове `ls`.

Каждый файловый/HTTP инструмент связан со своим экземпляром `FilesystemTools`.
`self` и backend не входят в схему LLM; разные экземпляры работают с разными workspace
без глобальных переменных. Для `.invoke()`/`.ainvoke()` достаточно передать обычные
аргументы, например `{"path": "input/note.md", "n": 2}` для head.
Список `toolkit.tools` хранит инструменты, созданные напрямую через `tool(...)`.
Схемы выводит LangChain; дополнительная генерация Pydantic-моделей не используется.
Ошибки типов и отсутствующие обязательные аргументы возвращаются как наблюдения.
Лишние поля обрабатываются по умолчанию LangChain (игнорируются).

Готовый [FilesystemMiddleware](https://docs.langchain.com/oss/python/langchain/middleware/built-in#filesystem)
из Deep Agents добавляет файловые tools, а
[FilesystemBackend](https://docs.langchain.com/oss/python/deepagents/backends)
обеспечивает доступ к реальным файлам. По умолчанию middleware работает с файлами
в состоянии графа. Здесь используется собственный `FilesystemBackend`: задание требует
восемь tools и конкретные контракты, лимиты, защиту оригиналов и move без перезаписи.
Для использования готового backend эти правила всё равно потребовали бы адаптации.

**Контракты tools**

Имена: `cat`, `head`, `tail`, `grep`, `ls`, `write`, `move`, `web_fetch`.
Аргументы имеют строгие типы и описания. Ошибки валидации, отсутствующие файлы,
конфликты, HTTP-ошибки и таймауты возвращаются как наблюдения:

```json
{"ok": true, "data": {"path": "input/note.md", "text": "...", "truncated": false}, "error": null}
```

```json
{"ok": false, "data": null, "error": {"code": "not_found", "message": "File or directory does not exist."}}
```

Валидационные наблюдения сериализованы в JSON-строку согласно контракту BaseTool;
после разбора это тот же конверт. HTTP-ошибки дополнительно сохраняют метаданные в `data`.

Пути tools относительны `workspace`: `input/note.md`, `data/courses/note.md`,
`catalog.json`. Префикс `workspace/` в аргументах добавлять не нужно.
Нормализация и `resolve()` выполняются перед доступом; выход через `../`, symlink
или junction за границы рабочей области блокируется. Рекурсивный `grep` пропускает
символические ссылки; `ls` показывает их без чтения целевого объекта.

`move` разрешён только `input → data` и `data → data`, создаёт родителей,
сохраняет байты и возвращает старый/новый путь. Конфликт возвращает ошибку;
на Windows используется настоящий `os.rename` без перезаписи. На POSIX применяется
`link/unlink` без копирования содержимого, в пределах одной файловой системы.
Файловые вызовы и обновление каталога сериализованы общей блокировкой.

`write` создаёт UTF-8-артефакты и поддерживает overwrite/append. Чтобы сохранить
оригиналы, запись в `input` и изменение существующего файла в `data` запрещены.
Изменяемые служебные файлы храните отдельно, например `workspace/catalog.json`.
`grep` ищет буквальную подстроку с учётом регистра, возвращает номера строк с 1,
`has_more` и сведения о пропущенных больших/невалидных файлах.
`cat/head/tail` допускают UTF-8 любых расширений, в том числе служебный JSON.
`web_fetch` принимает HTTP(S) текст/HTML, проверяет перенаправления, не пишет на диск.

**Трассировка LLM и tools в Langfuse**

Зафиксирован `langfuse==5.3.0`. Общий [compose.yaml](../compose.yaml) поднимает
локальный Langfuse 4.94.0 и его хранилища. Для подготовки выполните из `lab1`:

```powershell
uv run --frozen python scripts/setup_langfuse.py
docker compose up -d --build --wait --wait-timeout 300
```

Скрипт генерирует секреты в корневом `lab1/.env`, настраивает локальные ключи проекта
в `.env` агента и включает трассировку. Для хоста используется
`LANGFUSE_BASE_URL=http://localhost:3000`, для контейнера Compose задаёт
`http://langfuse-web:3000`. Интерфейс: http://localhost:3000, логин и пароль —
`LF_USER_EMAIL` и `LF_USER_PASSWORD` в `lab1/.env`. Проект `file-organizer` создаётся
при первом старте. Подробности и версии хранилищ — в [README lab1](../README.md).

Само приложение без настройки оставляет `LANGFUSE_ENABLED=false`; скрипт локального
развёртывания включает его. Отключить трассировку на хосте можно через `.env` агента,
а в Docker — через `LANGFUSE_ENABLED` корневого `.env`. Таймаут SDK по умолчанию 5 с.
При включённой трассировке оба ключа обязательны. Секреты остаются в `.env` или окружении.
После изменения настроек перезапустите CLI обычной командой `uv run --frozen file-organizer`.

`FileOrganizerAgent` создаёт адаптер `LangfuseTracing`. Его callback один раз
привязывается к графу через `.with_config(callbacks=...)` и наследуется вызовами
модели и tools. При каждом `ainvoke` в metadata передаётся `langfuse_session_id`,
равный текущему `ChatSession.session_id`; отдельные реплики становятся трассами,
а общий ID объединяет их в диалог. При `/reset` меняется ID и начинается новая
группа трасс. `/reconnect` пересоздаёт граф с тем же callback и сохраняет историю.

В интерфейсе Langfuse откройте проект, раздел Traces для отдельного запуска
или Sessions для диалога. Будут видны промпты, ответы модели, вызовы `load_skill`,
аргументы `write`, результаты файловых и MCP-инструментов, длительность и usage
при наличии данных провайдера. Скрытые внутренние рассуждения модели не добавляются.
Тексты документов из `cat` и выбранные выдержки тоже попадают в локальные трассы.
Значения Settings, API-ключи и заголовки подключения мы в metadata не передаём.

`ToolResultCallbackHandler` помечает `ToolResult(ok=False)` как ошибку инструмента
в трассе, изменяя только копию сообщения для Langfuse. Наблюдение, получаемое LLM,
остаётся прежним. Внутренние запросы MCP-сервера к Elasticsearch отдельно не трассируются.
Сетевые ошибки SDK не означают ошибку организации файлов или индексации; сам факт
включения трассировки не подтверждает доставку событий на сервер.

CLI вызывает `agent.close()` в `finally` при выходе, EOF, прерывании или ошибке.
Адаптер завершает клиент и отправляет очередь событий в отдельном потоке.
В собственном Python-запуске также используйте `await agent.close()` в `finally`.
Режим `--check` проверяет tools/MCP, но не инициализирует Langfuse и не проверяет
подключение к нему. Если трассировка отключена, клиент и фоновые потоки SDK не создаются.

Документация: [LangChain/LangGraph](https://langfuse.com/integrations/frameworks/langchain),
[Sessions](https://langfuse.com/docs/observability/features/sessions).

**Подключение Elasticsearch**

`MCP_URL` — адрес MCP endpoint, например `http://localhost:8000/mcp`,
а не REST-адрес Elasticsearch `http://localhost:9200`.
Удалённая авторизация при необходимости задаётся полным значением заголовка
`MCP_AUTHORIZATION`, например `Bearer ...` или `ApiKey ...`.

Поддерживаются `streamable_http` и `stdio`. Для `stdio` задайте
`MCP_SERVER_COMMAND`, JSON-массив `MCP_SERVER_ARGS` и JSON-объект `MCP_SERVER_ENV`.
Команда запуска задаётся оператором из окружения и не предоставляется LLM как shell tool.
Названия переменных Elasticsearch в `MCP_SERVER_ENV` зависят от выбранного сервера;
учётные данные Elasticsearch клиент напрямую не использует.

При включённом Elasticsearch на старте выполняется MCP handshake и `list_tools`.
Клиент проверяет наличие upsert_excerpts, search_excerpts, sync_document_path и их
основных аргументов. Обнаруженные tools хранятся внутри MCP-клиента как транспортные
объекты; агент получает три явно объявленные обёртки из `adapter/tool/elastic_tools.py`:
elastic_upsert_excerpts, elastic_search_excerpts, elastic_sync_document_path.
Лишние операции сервера в набор агента не попадают.

`FileOrganizerAgent.make_excerpt(path, start_line, end_line)` вырезает точные строки
через `ExcerptBackend`, возвращает текст, длину и хеш. Границы с 1 включительно,
переводы строк сохраняются. Лимит — 4000 символов; при превышении возвращается
`excerpt_too_large` с фактической длиной и `suggested_end_line`. Если первая строка
сама длиннее лимита, подсказка равна None. Исходный файл ограничен 20 КиБ.

Агент вызывает make_excerpt для каждого выбранного диапазона, затем передаёт
`elastic_upsert_excerpts` метаданные документа и список `{start_line, end_line, summary}`.
Поля text и content_hash в аргументах LLM отсутствуют. Python сам собирает эти поля
для MCP. Все выдержки одного документа передаются одним списком.
Подготовленные диапазоны связываются по пути и номерам строк с хешем версии файла.
При отсутствии подготовки возвращается `excerpt_not_prepared`, при изменении файла —
`source_changed`. Для отдельно запрошенной повторной индексации после переноса
подготовка выполняется по новому пути. Обычный перенос использует только
`elastic_sync_document_path`, не пересоздавая выдержки.
Хранилище подготовки ограничено 256 диапазонами в памяти (старейшие вытесняются),
очищается при /reset и закрытии CLI. make_excerpt доступен и без Elasticsearch.
MCP-контракт не меняется: сервер получает готовые цитаты, хеш и метаданные.
Дубли диапазонов отклоняются до сетевой записи.
Инструмент синхронизации проверяет UUID, наличие нового файла в data/ и его хеш
по записи каталога. Старый current_path в каталоге допускается: перед MCP-вызовом
обёртка сохраняет новый путь и pending_sync. Подтверждённый ответ того же UUID/пути
с matched>0 переводит статус в indexed; ошибка, усечение или matched=0 оставляют
pending_sync с причиной. Ответ содержит catalog_updated, catalog_status и
index_updated. При catalog_update_failed с index_updated=true индекс уже обновлён,
а последняя запись каталога не удалась; повторяют sync, сохраняя прежний UUID.
Ошибка локальной проверки файла/хеша возвращается до изменения каталога и обращения
к MCP. Причину нужно исправить, не выдавая синхронизацию за выполненную.
Перед записью `JsonCatalogBackend` проверяет наличие UUID в каталоге и совпадение пути
и хеша, а также точное совпадение title/category. Различие метаданных возвращает
catalog_metadata_mismatch до сетевого вызова. Сначала каталог должен содержать запись
документа. После ответа MCP инструмент
проверяет UUID и число записанных выдержек и немедленно сохраняет `indexed`, до
возврата управления модели. При ошибке или неподтверждённом результате сохраняет
`error` с причиной. Остальные записи и метаданные остаются прежними. В результате
возвращаются `catalog_updated` и `catalog_status`. Проверка поиска выполняется после
этого и не откладывает сохранение статуса до конца обработки всей коллекции.

Перемещение, Elasticsearch и файл каталога не являются общей транзакцией.
Автоматическая запись статуса внутри sync не устраняет необходимость вызвать
этот tool после move. Если MCP подтвердил
запись, но каталог сохранить не удалось, возвращается `catalog_update_failed`
с `index_written=true`, без ложного сообщения об успехе. Статус можно восстановить
повторной идемпотентной записью после исправления причины. Обычный tool `write`
отклоняет попытку вернуть неизменённый документ из indexed в not_indexed устаревшей
копией каталога: агент должен перечитать актуальный каталог.

Выбор выдержек выполняется по содержанию: полезные факты, правила, примеры и решения
с необходимым контекстом, а не последовательная нарезка всего файла. `summary`
объясняет содержание выбранного фрагмента. `suggested_end_line` — только технический
потолок длины: агент должен искать смысловые границы внутри выбранного раздела.
Это правило выбора в промпте и skill, не автоматическая оценка полезности Python-кодом.

Вызовы имеют таймаут, ограниченный ответ и общий конверт ошибок. MCP-сессия открывается
заново для каждого вызова, поэтому таймаут не оставляет общей сломанной сессии.
Использован совместимый зафиксированный `langchain-mcp-adapters==0.3.2`;
текущая документация LangChain также предлагает новый `langchain.mcp.MCPAdapter`.

Учебный индекс по умолчанию — `lab1-excerpts`. Эта настройка задаёт инструкцию
агенту; фактическое ограничение доступа индексом обеспечивается правами MCP-сервера
и ключа Elasticsearch. Сервер только с поиском не проходит проверку обязательных
MCP-операций. При ошибке подключения файловая организация остаётся доступной.
Клиент и MCP-сервер не создают индекс явно и не проверяют его схему.
Индекс с нужной схемой подготавливается отдельно; выдержки записываются
только по явной просьбе. Автосоздание при записи зависит от настроек Elasticsearch.

**Ключ LLM и аккаунт Codex**

По умолчанию используется OpenAI API и переменная `OPENAI_API_KEY`.
Можно создать API-ключ в том же аккаунте OpenAI; подписка ChatGPT и биллинг API
управляются отдельно. Текущая сессия Codex не передаёт Python-процессу доступ к LLM.
Codex используется здесь для разработки и тестов, а не как скрытый backend модели.
Ключи не включены в проект; `.env` исключён из Git.
Для совместимого локального сервера можно задать `OPENAI_BASE_URL`, `LLM_MODEL`
и фиктивный ключ, если сервер не требует авторизации. Модель/endpoint должны
поддерживать стандартный OpenAI tool calling и переданные параметры.

**Параметры, выбранные по умолчанию**

| Параметр | Значение и смысл |
| --- | --- |
| Python | 3.12–3.13; проверено на 3.12.11 |
| Агент | `langchain==1.5.2`, `langgraph==1.2.24`, `create_agent` |
| LLM | `gpt-4.1-mini`, temperature 0, максимум 4096 токенов ответа |
| Запрос LLM | 60 с, автоматические повторы отключены, parallel_tool_calls=false |
| Одна реплика | 600 с и 300 шагов графа; шаг — не обязательно один tool call |
| MCP | По умолчанию включён; Streamable HTTP, localhost:8000/mcp; discovery 15 с, вызов 20 с |
| Индекс | `lab1-excerpts`, отдельный учебный индекс, права настраиваются на сервере |
| Файлы | 20 КиБ на чтение и итоговый размер write |
| Ответ | 12 000 символов текста; до 200 записей ls/совпадений grep |
| HTTP | 15 с, 64 КиБ тела, до 5 перенаправлений |
| Память | Только RAM до выхода; `/reset` удаляет историю текущего потока |
| Документы | Оригиналы защищены от write, каталог находится вне data/input |

Все значения, которые меняются через окружение, перечислены в `.env.example`.
Воспроизводимый набор маленьких UTF-8-документов, поступающие файлы и результат
организации находятся в [lab1_report](../lab1_report/README.md). Его подготовка
отделена от пользовательской коллекции в `workspace/`.

**Проверки без API-ключей**

```powershell
uv run --project .. --frozen pytest -q
uv run --project .. --frozen ruff check src tests
uv run --project .. --frozen ruff format --check src tests
```

Тесты проверяют файловые ограничения, неизменность байтов при перемещении,
схемы/ошибки tools, HTTP через MockTransport, настоящий MCP stdio handshake
с тестовым сервером, а также готовый граф со сценарной моделью без сетевых LLM-вызовов.
Тестовый MCP-сервер — только fixture, не подключение к настоящему Elasticsearch.
Зависимости компонента зафиксированы в pyproject.toml, общий lock — `../uv.lock`.
Окружение `../.venv` общее с MCP-сервером; workspace настроен в `../pyproject.toml`.
MCP SDK установлен зависимостью соседнего MCP-пакета в общем uv workspace.

**Проверка пользовательских сценариев с настоящей LLM**

```powershell
uv run --project .. --frozen python scripts/check_scenarios.py
```

Команда использует ключ и модель из `file_organizer/.env`, выполняет реальные запросы LLM и
запускает четыре реплики через CLI. Консольный ввод подставляется автоматически;
агент, память и файловые инструменты работают без подмены. Для каждого запуска
создаётся отдельная коллекция в `.tmp-scenarios/<id>/`: 12 исходных документов,
затем ещё два поступают во время открытой сессии. Пользовательский `workspace/`
не изменяется. Elasticsearch отключён. В `report.json` сохраняются история,
снимки каталога и SHA-256 файлов после каждой реплики. Ненулевой код завершения
означает, что хотя бы одна проверка не прошла.

Актуальные проверки и трассы: [lab1_report](../lab1_report/README.md).
[Старый прогон](../docs/scenario-check.md) сохранён как историческая диагностика,
его частичные результаты не подтверждают текущее состояние реализации.

**Документация, использованная при реализации**

- [Готовый create_agent](https://docs.langchain.com/oss/python/langchain/agents)
- [Память диалога и InMemorySaver](https://docs.langchain.com/oss/python/langchain/short-term-memory)
- [LangGraph quickstart](https://docs.langchain.com/oss/python/langgraph/quickstart)
- [Thinking in the Graph API](https://docs.langchain.com/oss/python/langgraph/thinking-in-graph-api)
- [Build checklist](https://docs.langchain.com/oss/python/langgraph/use-graph-api)
- [Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api)
- [LangChain MCP adapters](https://github.com/langchain-ai/langchain-mcp-adapters)
- [Текущий MCPAdapter](https://docs.langchain.com/oss/python/langchain/mcp)
- [ChatOpenAI](https://docs.langchain.com/oss/python/integrations/chat/openai)
- [API и ChatGPT: отдельный биллинг](https://help.openai.com/en/articles/9039756-managing-billing-for-chatgpt-and-the-api-platform)

**Контракт данных lab-1, раздел 06**

`catalog.json` — JSON-массив объектов `core/document.py:Document`:
`document_id`, `original_path`, `current_path`, `title`, `category`, `content_hash`,
`indexing_status`. Статусы: `not_indexed`, `pending_sync`, `indexed`, `error`.
Пустой файл остаётся в каталоге с `note`; выдержки для него не создаются.
UUID и SHA-256 UTF-8 содержимого не меняются при переносе. `write` проверяет
контракт каталога и уникальность UUID/текущих путей перед сохранением. Старый
каталог автоматически не переписывается: неверный формат даёт invalid_catalog.

`cat` возвращает `content_hash` и `line_count` — точное число реальных строк,
включая пустые. Для выдержки из всего короткого файла используйте строки
`1..line_count`, передав этот диапазон в make_excerpt. Инструмент проверяет
границы и длину и формирует текст без участия LLM. Агент исправляет
техническую ошибку в рамках запроса без нового подтверждения (не более двух
попыток исправления на документ). MCP принимает хеш вместе с title, category
и выбранными выдержками excerpts. Проверка по файлу выполняется локально в
`ElasticTools`, сервер проверяет формат метаданных и структуру диапазонов.
Серверный `core/excerpt.py:Excerpt`
содержит все обязательные поля выдержки из задания, включая excerpt_id и
indexed_at (UTC, назначает сервер). Имя content_sha256 заменено на content_hash.
