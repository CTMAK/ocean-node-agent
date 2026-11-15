# Отдельные образы CLI-агентов Ocean

CLI-контейнеры подключены к действующим terminal-v1 и chat-v1 режимам Node.
Этот документ описывает сборку и отдельный standalone Compose режим. Три образа:

| Агент | Версия | Образ |
|---|---|---|
| Codex CLI | 0.169.0 | `ocean/agent-codex:0.169.0` |
| Claude Code | 2.1.325 | `ocean/agent-claude:2.1.325` |
| OpenCode | 1.19.5 | `ocean/agent-opencode:1.19.5` |

Платформа первого стенда — Linux amd64. Используются официальные нативные
пакеты из npm: Codex Linux x64, Claude Linux x64 glibc и OpenCode Linux x64
baseline (без требования AVX2). Claude и OpenCode требуют как минимум SSE4.2;
тип виртуального CPU должен предоставлять эти инструкции. `versions.json` закрепляет версии, tarball URL,
SHA-512 архивов и digest общего Node.js 24 / Debian Bookworm образа. Установка
проверяет SHA-512 до распаковки. Инсталляционные скрипты npm не выполняются;
полный нативный пакет сохраняется с его дополнительными ресурсами.
Версии системных apt-пакетов не закреплены; повторная сборка не обещает
побайтовое совпадение образа. Для развёртывания сверяйте итоговый image ID.

## Сборка и проверка

Из корня `ocean-node-agent` на машине с Docker:

```bash
sudo python3 containers/agents/manage.py --report /tmp/ocean-agent-images.json
sudo python3 containers/agents/manage.py --check-only
sudo python3 containers/agents/manage.py --agent codex --check-only
```

Проверки запускают настоящие контейнеры: `--version`, `--help`, UID 1000,
read-only root filesystem, запись workspace и state, отсутствие Docker socket,
сохранение state после удаления контейнера и отсутствие state в другом volume.
Все проверки выполняются с `--network none`, без API keys и вызова моделей.
Временные проверочные volumes удаляются по точным созданным именам.
Существующие images, volumes и служба Node не очищаются и не перезапускаются.

На старом Docker builder используется обычный `COPY`; executable bit
`entrypoint.sh` хранится в Git. BuildKit не обязателен.

## Запуск без Compose

На текущем worker Docker Compose plugin не установлен. Для проверки образов
достаточно `manage.py`; ручной запуск возможен обычным Docker:

```bash
sudo docker run --rm --pull never --network none --read-only \
  --cap-drop ALL --security-opt no-new-privileges:true \
  --memory 2g --memory-swap 2g --cpus 1 --pids-limit 256 \
  --tmpfs /tmp:rw,exec,nosuid,nodev,size=268435456,mode=1777 \
  --mount type=volume,src=ocean-codex-session-001-state,dst=/agent-state \
  --mount type=volume,src=ocean-codex-session-001-workspace,dst=/workspace \
  ocean/agent-codex:0.169.0 --version
```

Имена volumes содержат уникальный ID сессии. Примеры Compose ниже требуют
отдельно установленного Docker Compose V2 и предназначены для оператора.

## Контейнер на сессию

Образ общий для версии агента. Каждый пользователь/проект/сеанс получает
отдельный контейнер и отдельные volumes. В Compose это обеспечивается
**уникальным project name**: не используйте один `-p` для разных сессий.
Один профиль выбирает один CLI; `docker compose up` запускает только справку,
а не постоянный сервис агента.

```bash
cd containers/agents
sudo docker compose -p ocean-codex-session-001 --profile codex run --rm codex --version
sudo docker compose -p ocean-claude-session-002 --profile claude run --rm claude --help
sudo docker compose -p ocean-opencode-session-003 --profile opencode run --rm opencode --help
```

Внутри контейнера:

- `/workspace` — отдельный рабочий volume;
- `/agent-state/home` — HOME, настройки, история и возможные login credentials;
- `/agent-state/cache` — кэш;
- `/tmp` — ограниченный tmpfs;
- git, ripgrep, Python 3.11, Node.js 24, tmux и procps — инструменты окружения.

Состояние остаётся в volume после `run --rm`. `down -v` удаляет данные этого
Compose project и не требуется для обычного завершения сессии. Не передавайте
agent-state целиком в будущий checkpoint: HOME может содержать credentials.
Адаптер должен явно разделять сохраняемую историю, конфигурацию и секреты.
Эти volumes пока не подключены к Ocean ZFS и не получают его checkpoint/backup.

Контейнер работает непривилегированно, без capabilities, с read-only root,
no-new-privileges, лимитами CPU, памяти и процессов. Docker socket и ключи
Storage/Node не передаются. Доступ к образам и запуску остаётся у доверенного
оператора; это не публичный API произвольного запуска контейнеров.

## Отдельный ручной режим с сетью

Базовая конфигурация отключает сеть. `compose.online.yaml` явно включает
обычный Docker bridge для ручной разработки; это не production egress policy.
Он не публикует host ports. API keys берутся только из окружения процесса
Compose; реальные ключи не записываются в Dockerfile, Git или примеры.
CLI-подписки и другие способы входа на этом этапе не проверены.

Например, передайте `ANTHROPIC_API_KEY` в окружение запуска, затем:

```bash
sudo --preserve-env=ANTHROPIC_API_KEY docker compose \
  -f compose.yaml -f compose.online.yaml \
  -p ocean-claude-session-002 --profile claude run --rm claude
```

Для Codex аналогично передаётся `OPENAI_API_KEY`. Передача ключа в окружение
сама по себе не подтверждает успешный вход конкретной версии CLI: выполните
штатную процедуру auth/login выбранного инструмента. Для OpenCode выбирается
и настраивается provider. Model requests в отчёте подготовки не заявляются.
Онлайн-режим не включает флаги обхода подтверждений или sandbox агента.

## Подключение к Node и Backend

Node поддерживает `terminal-v1` (PTY/tmux) и `chat-v1` (native protocols), выбор образа по
административному реестру pinned image IDs. Backend сохраняет UUID, тему,
каталог, пользователя через проект и предоставляет браузерный WebSocket.
Протокол и ограничения — [терминальные сессии](../../docs/terminal-sessions.md).

Нельзя подменять основной `image` test-v1 этими образами. Для CLI используется
отдельный `terminal_images` registry. Обычный entrypoint образа по умолчанию
печатает help; Node явно запускает интерактивный CLI внутри tmux. `procps`
нужен, в частности, для pid-managed app server текущего Codex CLI.

Эти standalone Compose volumes не получают автоматический ZFS checkpoint.
Node terminal mode отдельно подключает scoped FUSE workspace. Native
conversation resume в chat-v1 и выдача account-login URL проверены отдельно:
[чат](../../docs/chat-sessions.md), [resume](../../docs/native-resume.md).
Реальные CLI проверены с fixture upstream, без платной inference. Standalone
Compose сам не добавляет bypass-флаги; Node явно отключает внутреннюю sandbox
при запуске CLI, сохраняя внешнюю политику контейнера.

## Источники установки

- Codex: https://github.com/openai/codex
- Claude Code: https://code.claude.com/docs/en/setup
- OpenCode: https://opencode.ai/docs/
