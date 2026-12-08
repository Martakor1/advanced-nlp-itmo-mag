# Сверка с требованиями лабораторной № 1

Источник — [раздел lab-1 сохранённого задания](assignment.html#lab-1).
Здесь разделены реализация, автоматическая проверка и наблюдаемое поведение LLM.
Наличие кода или теста со сценарной моделью само по себе не доказывает успешный
диалог с настоящей моделью.

**Статус основного прогона: пройден.** [acceptance.json](demo-final/acceptance.json)
подтверждает 34/34 проверки настоящей девятирепличной CLI-сессии;
[fixture-checks.json](demo-final/fixture-checks.json) — 14 документов, 3 индексированных
документа и 8 точных выдержек без ошибок. [process.json](demo-final/process.json)
содержит код завершения 0. Пройдены 121 тест агента и 27 MCP, Ruff обоих компонентов.
Ниже приведены конкретные основания; прежние неуспешные прогоны сохранены отдельно
как диагностика и не подменяют итоговый результат.

Пути в колонке «Проверка» относительны `lab1`. Все названные pytest-тесты
находятся в `file_organizer/tests` либо `elastic-mcp/tests`; текущие результаты
запуска сохраняются в [checks](checks/).

## 01–02. Результат, среда и входные данные

| Требование HTML | Реализация или материал | Проверка и статус |
| --- | --- | --- |
| Классификация по содержанию, предложение структуры, реальный input → data; оригиналы не переписываются | [Системный промпт](../file_organizer/src/file_organizer/core/lang_graph_agent_conversation.py), skill [organize-files](../file_organizer/src/file_organizer/skills/organize-files/SKILL.md), `FilesystemBackend.move` | `test_move_removes_origin_preserves_bytes_and_supports_reorganization`, `test_write_protects_documents`; реплики 1–2: прочитаны 11 непустых файлов, предложены темы, пользователь подтвердил структуру; все 12 перенесены, байты неизменны |
| Перенос между папками data, просмотр коллекции и уточнения в диалоге | `FilesystemTools.ls/cat/move`, `ChatSession`, библиотечный checkpointer | `test_real_graph_moves_bytes_remembers_turn_and_sees_new_files`; реплики 3–4 и 8 выполнены, UUID/hash/original_path сохранены |
| Индексация только по просьбе; документы могут оставаться неиндексированными | Промпт, skill [index-excerpts](../file_organizer/src/file_organizer/skills/index-excerpts/SKILL.md), статусы `Document` | `no_indexing_before_user_request=true`; итог: 3 indexed, 11 not_indexed, новые документы не индексировались |
| Python, готовый ReAct на LangGraph, LLM с tools, интерактивный CLI | `create_agent` в `LangGraphAgentConversation`, `OpenAIModelAdapter`, `adapter/cli/main.py` | `test_provider_parameters_are_compatible_with_locked_dependencies`, `test_exactly_eight_described_typed_tools`; реальная CLI-сессия завершена: 9 реплик и /exit, exit0 |
| Зависимости зафиксированы, подключение через окружение, секреты вне Git | Общий `uv.lock`, два `pyproject.toml`, `.env.example`, `.gitignore`, `Settings.from_env` | `test_shell_env_wins_and_workspace_is_independent_of_cwd`, `test_invalid_config_error_output_does_not_expose_secret`; проверка Git отдельно перед сдачей |
| ≥10 UTF-8 TXT/MD, ≥3 темы, ≤20 КиБ; пустой, неоднозначный, одинаковые имена в разных папках | [fixtures](fixtures/README.md): 12 исходных файлов, `manifest.json`, `empty.txt`, `ambiguous.md`, два `note.md` | `report_fixture.py` сверяет размеры, хеши, число и происхождение документов; исходный набор подготовлен |
| Два файла вне input, добавленные во время открытой сессии, без watcher и перезапуска | `fixtures/arrivals`, команда `report_fixture.py arrive`; повторный `ls` | `test_fresh_stable_single_level_ls`; реплика 9: свежий ls, два новых move, прежние документы не изменены; acceptance `arrivals_only_two_new_files_moved=true` |
| Рабочая область ограничена workspace, служебный каталог отдельно от data | `FilesystemBackend._resolve`, `workspace/catalog.json` | `test_traversal_is_rejected`, `test_external_absolute_paths_are_rejected`, `test_external_symlinks_cannot_escape` |
| Отдельный учебный индекс, исходники/результат/каталог и экспорт либо воспроизводимое создание | `scripts/create_index.py`, отдельный индекс `lab1-report-…` в `run_demo.py`, `v1.json` | `test_schema_includes_complete_persistent_excerpt`; сохранены `demo-final/excerpts.json` и workspace; проверено восстановление через `restore_index.py` |
| Дисковая история, watcher и обход всего диска не требуются | История только `InMemorySaver`, файловый доступ только через tools в workspace | Ограничение описано в [README](../README.md); фонового обхода нет |

## 03. Контракты восьми инструментов

Код tools: [filesystem_tools.py](../file_organizer/src/file_organizer/adapter/tool/filesystem_tools.py)
и [web_fetcher_tool.py](../file_organizer/src/file_organizer/adapter/tool/web_fetcher_tool.py).
Безопасный I/O: [filesystem_backend.py](../file_organizer/src/file_organizer/adapter/tool/filesystem_backend/filesystem_backend.py).
Схемы входов и описания экспортированы в [tool_catalog.json](graphs/tool_catalog.json).

| Tool и обязательное поведение | Проверяющие тесты |
| --- | --- |
| `cat(path)`: путь, исходный текст, `truncated`, bounded output | `test_cat_head_tail_unicode_and_newlines`, `test_output_and_input_limits`, `test_backend_returns_raw_text_metadata_and_mutation_results` |
| `head(path,n)`: первые n строк, положительное целое, короткий файл целиком | `test_cat_head_tail_unicode_and_newlines`, `test_invalid_line_counts_are_observations`, `test_invalid_line_count_is_observation` |
| `tail(path,n)`: последние n строк в исходном порядке, пустой результат для пустого файла | `test_cat_head_tail_unicode_and_newlines`, `test_empty_tail`, тесты неверного n выше |
| `grep(pattern,path,recursive,max_matches)`: буквальная подстрока, путь/номер с 1/строка, предел и остаток | `test_literal_recursive_grep_and_limit`, `test_grep_skips_invalid_utf8_and_large_files_in_folders` |
| `ls(path)`: свежий один уровень, стабильный порядок, имя/тип/размер | `test_fresh_stable_single_level_ls`, `test_real_graph_moves_bytes_remembers_turn_and_sees_new_files` |
| `write(path,content,mode)`: UTF-8 overwrite/append, создание родителей, каталог и новые артефакты | `test_write_service_artifacts_and_modes`, `test_write_protects_documents`, `test_empty_document_catalog_record_and_rejected_legacy_shape` |
| `move(source,destination)`: input → data или data → data, родители, без молчаливой перезаписи; исходник исчез, байты те же | `test_move_removes_origin_preserves_bytes_and_supports_reorganization`, `test_move_name_conflict_does_not_change_either_document`, `test_move_is_only_for_document_organization` |
| `web_fetch(url)`: текст/HTML, исходный/конечный URL, HTTP-статус, timeout, ограничение и `truncated` | `test_web_redirect_text_and_metadata`, `test_web_output_is_bounded`, `test_fetcher_keeps_http_body_and_tool_limits_unicode_output`, `test_web_http_error_has_status_observation`, `test_web_timeout_is_observation` |
| Описания, типы аргументов, единый конверт успеха/ошибки; ошибки — наблюдения модели | `test_exactly_eight_described_typed_tools`, `test_result_contract`, `test_missing_argument_is_observation`, `test_validation_handler_accepts_pydantic_v1_and_v2`, `test_missing_and_directory_are_observations` |
| Нормализация пути, разрешение symlink, запрет выхода через ../ и внешние ссылки | `test_traversal_is_rejected`, `test_external_absolute_paths_are_rejected`, `test_external_symlinks_cannot_escape`, `test_agent_rejects_external_input_symlink` |

HTTP проверяется воспроизводимо через `httpx.MockTransport`, без внешнего сайта.
Статус тестов следует брать из [pytest-agent.txt](checks/pytest-agent.txt),
а не из наличия названий в этой таблице.

Приложение дополнительно проверяет автоматическое ведение каталога в move:
`test_application_move_registers_12_sources_and_2_arrivals_without_model_catalog_write`,
`test_application_indexed_move_preserves_identity_and_immediately_marks_pending`,
`test_invalid_catalog_prevents_physical_move`,
`test_catalog_commit_failure_reports_completed_physical_move`,
`test_changed_tracked_source_is_rejected_before_move` из `test_catalog_move.py`.
Низкоуровневый backend не ведёт JSON сам: `FileOrganizerAgent` подключает
`JsonCatalogBackend` к `FilesystemTools`, а модель выбирает тему и путь назначения.

## 04. Задание: десять действий

| Пункт HTML | Реализация и свидетельства |
| --- | --- |
| 1. Готовый ReAct, LLM, восемь tools, MCP-discovery, лимиты/таймауты | `LangGraphAgentConversation.configure_tools`, `FileOrganizerAgent.initialize`, `ElasticsearchMCPAdapter.discover_tools`; готовый `create_agent` разрешён примечанием HTML. [Граф](graphs/README.md), тесты `test_discovery_timeout`, `test_call_timeout_is_an_observation`, `test_recursion_limit_stops_tool_loop_and_resets_failed_session`, `test_turn_timeout_resets_memory_without_repeating_completed_move` |
| 2. Системный промпт: роль, пути, категории, неоднозначности, конфликты, каталог, Elastic, skills; данные не инструкции | `LangGraphAgentConversation.system_prompt`, передача `system_prompt` отдельно от `HumanMessage`; полный текст в исходнике. Реплика 1 отмечает неоднозначность, реплика 2 содержит решение пользователя; оба note.md сохранены |
| 3. CLI и история: каждый новый user один раз, корректные tool_call_id, контекст, выход | `ChatSession.ask/reset`, `reply`, `cli.run`; тесты истории; acceptance подтверждает 9 user, 142 уникальных сообщения, 62 полные уникальные пары call/result, одну сессию и сохранение истории без повторного добавления |
| 4. Понимание фактического графа | [graphs/README.md](graphs/README.md), `langgraph.mmd/json/svg` из `get_graph()`, компонентная схема отдельно; `demo-final/events.jsonl` содержит run_id и переходы model/tools, соответствующая acceptance-проверка true |
| 5. Осмотр, чтение содержимого, темы, объяснение неоднозначности, move, каталог, итог | Skill `organize-files`; реплики 1–2 и итоговый каталог сохранены; 12 исходных документов организованы, независимая проверка происхождения/байтов/каталога успешна |
| 6. Просмотр, перенос между data, новый ls после пополнения, без копий старых | Реплики 3–4/8–9: два data→data и два поступивших файла, свежие ls/cat, сохранение прежних ID и байтов подтверждены acceptance |
| 7. Запись и поиск через отдельный MCP, не прямой вызов ES из агентского tool | `ElasticTools` → `ElasticsearchMCPAdapter` → FastMCP → usecase → `ElasticRepository`; основной диалог выполнил 6 MCP-upsert, 2 поиска, 1 sync; тесты transport/discovery и отдельная реальная HTTP-проверка дополняют stdio-демонстрацию |
| 8. Два skills, метаданные первоначально, полный текст по необходимости | `SkillTools._read_metadata/load_skill`, два пакетных SKILL.md; фактические имена organize-files/index-excerpts вместо подчёркиваний. Первый загружен перед move в реплике 2, второй перед записью в реплике 5; всего два load_skill, без повторных загрузок. Начальные метаданные проверены по production-исходнику |
| 9. Стабильная идентичность, актуальные пути, точные ссылки, повтор без дублей | `Document`, `ExcerptBackend`, `UpsertExcerptsRequest.to_model`, устойчивый excerpt_id, sync; идентичность и байты сохранены, повторные 8 ключей совпадают, после переноса индекс/каталог/диск согласованы |
| 10. Показательный диалог, run_id, tools, ошибки, переходы | `run_demo.py` сохраняет `dialogue.md/json`, `messages.json`, `events.jsonl`, индекс после реплик и итоговые checks; реальные ошибки/восстановление дополнительно в [failure_recovery.md](checks/failure_recovery.md), история Langfuse — [historical](traces/historical/README.md) |

## 05–06. MCP/Elasticsearch и контракт для лабораторной № 3

| Требование HTML | Код, артефакт или проверка |
| --- | --- |
| MCP-запись/обновление и поиск; зафиксированные сервер/версии/команды | FastMCP [server.py](../elastic-mcp/src/elastic_mcp/adapter/in_/server.py): `upsert_excerpts`, `search_excerpts`, `sync_document_path`; `mcp==1.30.0`, `elasticsearch[async]==9.2.0`, ES9.2.0; команды в [общем README](../README.md) |
| Выдержка — точные исходные строки; summary отдельное поле, короткий документ допускается целиком | `FileOrganizerAgent.make_excerpt`, `ExcerptBackend.make/prepare`, `ExcerptCoreView`; `report_fixture.py verify` сверяет цитату по строкам и hash текущего файла. Выбор смысловой ценности — LLM, не доказан unit-тестами |
| Устойчивый ключ, повтор той же версии без дублей, перенос обновляет current_path всех выдержек | SHA-256 `[document_id,content_hash,start_line,end_line]`, bulk index по `_id`, `update_by_query` по UUID; `test_id_is_stable_across_moves_but_changes_with_version`, `test_rest_upsert_checks_bulk_then_removes_old_selections`, `test_sync_errors_are_not_success_and_retry_uses_parameters`, `test_sync_updates_catalog_before_mcp_and_immediately_on_success` |
| По просьбе индексировать выбранные документы; поиск выдаёт цитату/путь/строки/UUID, затем read источника | Реплики 5–6: `elastic_upsert_excerpts`, `elastic_search_excerpts`, затем cat найденного источника; `search_returns_source_metadata_then_cat_opens_it=true` |
| ≥3 непустых индексированных документа и полезный лексический запрос; embeddings не требуются | BM25 в `ElasticRepository.search`; экспорт содержит 3 документа/8 выдержек, полезный запрос об индексе и BM25 возвращает источник; обе независимые проверки успешны |
| Недоступность MCP/ES сообщается, файлы продолжают организовываться, ложного успеха нет | `test_mcp_outage_allows_files_and_reconnect`, `test_discovery_failure_does_not_expose_secrets`, `test_safe_transport_errors`; [реальная интеграционная проверка](checks/failure_recovery.md) — без LLM, с отказом ES за доступным MCP |
| Перенос выполнен, индекс недоступен: pending_sync, повтор исправляет путь | `elastic_sync_document_path`, `test_failed_sync_keeps_new_catalog_path_pending_then_retry_marks_indexed`, `test_unconfirmed_sync_is_pending_error_observation`, `test_confirmed_sync_reports_catalog_write_failure_separately`; [failure_recovery.json](checks/failure_recovery.json) сохраняет реальные MCP observations. Вызов действий там задан оркестратором, поэтому выбор модели подтверждается отдельно основной трассой |
| Каталог JSON/JSONL описан в README; обязательные поля документа | [Document](../file_organizer/src/file_organizer/core/document.py), раздел контракта [README](../README.md): `document_id, original_path, current_path, title, category, content_hash, indexing_status`, дополнительно `note`; `test_empty_document_catalog_record_and_rejected_legacy_shape` |
| Все обязательные поля выдержки | [Excerpt](../elastic-mcp/src/elastic_mcp/core/excerpt.py): `excerpt_id, document_id, current_path, title, category, text, start_line, end_line, content_hash, indexed_at`, дополнительно `summary`; `test_schema_includes_complete_persistent_excerpt` |
| Связь excerpt.document_id → catalog.document_id, относительный путь и навигация к соседним строкам | `report_fixture.py verify` проверяет UUID, существование текущего файла, диапазоны с 1 включительно, SHA-256; для просмотра доступны cat/head/tail/grep. Отдельный навигационный агент появится в №3 |
| document_id не зависит от пути, UUID назначается один раз; hash относится к байтам | `JsonCatalogBackend.plan_move/commit_move` назначают UUID4/hash в Python и сохраняют запись. Основной прогон подтвердил 14 постоянных ID, неизменные hash/original_path после move; ручной генератор UUID не вызывался |
| Пустой файл с пояснением остаётся в каталоге, без пустых выдержек; статусы успеха/ошибки/синхронизации | В итоговом каталоге empty.txt имеет note/not_indexed, выдержек нет. Move индексированного файла сохраняет pending_sync, sync подтверждает matched и индекс/каталог переходят в indexed. Статусы актуальны после каждой реплики; сценарий отказа проверяет сохранение pending_sync |
| Проверка цитаты по текущим строкам/hash; обработка замены содержимого не обязательна | Локальный `ExcerptBackend.prepare` повторно читает неизменный файл и проверяет подготовленные диапазоны; сервер файлов не читает. Старые версии чистятся после успешного bulk, но полноценная работа с редактируемыми документами не заявлена |

Дополнительные проверки безопасной синхронизации:
`test_changed_moved_file_never_syncs_or_changes_catalog` отклоняет несовпадение
hash до MCP/записи каталога; `test_sync_rejects_another_catalog_documents_path`
защищает уникальность пути; неподтверждённый ответ не повышает статус до indexed.

## 07. Проверочные сценарии — критерии приёмки

| Сценарий | Что считать подтверждением | Основной реальный прогон |
| --- | --- | --- |
| Первичная организация | ≥10 прочитаны, ≥3 темы, byte/hash неизменны, input пуст, каталог соответствует диску | Пройден: 12 просмотрены, 11 непустых прочитаны; 12 реальных move, тематические папки и каталог подтверждены после реплики 2 |
| Диалог и просмотр | Одна сессия, актуальный просмотр, контекст, ровно один user на реплику, полные уникальные call/result | Пройден: 9 реплик, одна сессия, 142 сообщения, 62 пары call/result, без дублирования истории; все проверки истории acceptance=true |
| Перенос по уточнению | Старый путь отсутствует, новый существует, прежние UUID/hash/байты | Пройден: реплика 4 переносит search_project.md в courses, категория projects сохраняется; старый путь отсутствует |
| Пополнение input | Два файла реально добавлены при открытом CLI, новый ls, перемещаются только новые | Пройден: реплика 9, свежий ls и ровно два move из input, старые документы неизменны; итог 14 записей |
| Индексация и поиск через MCP | ≥3 документов, непустые точные цитаты, метаданные, полезный поиск и открытие исходника | Пройден: реплики 5–6, 3 документа/8 точных выдержек, MCP-поиск и cat источника, UUID/пути/строки подтверждены |
| Повтор и перенос после индексации | Те же ключи/число выдержек; поиск возвращает новый путь, файл и каталог согласованы | Пройден: реплики 7–8, 8 прежних ключей после повтора/переноса, sync без make_excerpt/upsert, поиск открывает data/reference/search.md |
| Skills | Для организации загружен organize-files, для индексации index-excerpts; не оба целиком заранее | Пройден: ровно два load_skill — organize-files в реплике 2 и index-excerpts в реплике 5; начальный контекст содержит только метаданные по проверке исходника |
| Конфликты и ошибки | Пустой/двойные имена без потери; отсутствующий файл, ../, внешний symlink, неверный n, недоступный MCP — контролируемые наблюдения | Автотесты и отдельный failure_recovery пройдены; в живой трассе ошибка cat директории вернулась not_file и обработана моделью. Пустой и оба note.md сохранены |
| Контракты tools | Все восемь отдельно проверены, web success/HTTP error/timeout | Актуальные результаты [pytest-agent.txt](checks/pytest-agent.txt), подробные test names выше; это контролируемые тесты, не решения LLM |
| Граф и завершение | Фактическая схема, видимый цикл model/tools, лимит останавливает цикл, /exit закрывает CLI | Пройден: экспортированная схема, events с run_id и model/tools; unit-тест лимита пройден; основной CLI завершился после /exit с кодом0 |

## 08–10. Комплект сдачи и границы

| Что сдавать | Где искать |
| --- | --- |
| Репозиторий с README: запуск, подготовка данных/индекса, пример диалога, граф, история, контракты | [README проекта](../README.md), README обоих компонентов, [graphs](graphs/README.md), этот комплект; финальная проверка Git/секретов выполняется перед коммитом |
| Код агента, восьми tools, системный промпт, MCP/ES, зависимости, два каталога skills | `file_organizer`, `elastic-mcp`, `compose.yaml`, `uv.lock`, `.env.example`; навыки поставляются в Python-пакете |
| Исходные данные, два поступающих файла, ожидаемые проверки, полученная data и каталог | [fixtures](fixtures/README.md), итог `demo-final/workspace` и успешный `fixture-checks.json`: 14 документов, исходные байты сохранены |
| Выгрузка индекса либо воспроизводимая команда создания | `demo-final/excerpts.json`: 8 записей; `restore_index.py` восстановил их через MCP в свежем индексе, [index-restore.json](checks/index-restore.json); `run_demo.py` воспроизводит живой диалог, `create_index.py` отдельно готовит mapping |
| Полные трассы сценариев без секретов, run_id, ответы, calls/results, ошибки, переходы | `demo-final/dialogue.md/json`, `messages.json`, `events.jsonl`, полная учебная Langfuse-сессия gzip; отдельно [исторический Langfuse](traces/historical/README.md), [проверка отказа](checks/failure_recovery.md), unit-тесты ошибок/лимитов |
| Ограничения, актуальные версии и понимание графа | README, lock, graph export. Число баллов не оценивается автоматически: веса HTML — 20/25/25/15/15, всего100 |

Отдельный письменный отчёт в задании не обязателен. Эта папка хранит требуемые
артефакты и проверяемые основания для README. Автоматические тесты, интеграционные
сценарии без LLM, исторические события Langfuse и основной живой диалог отмечены
отдельно, чтобы не подменять одни свидетельства другими.
