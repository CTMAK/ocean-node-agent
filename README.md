# Ocean Node Agent

[Запись файлов при работающем агенте: протокол, проверки и включение](docs/workspace-write.md).
На стенде 16.11.2026 включён `workspace.write/cas-v1`; проверено сохранение
через публичный Backend и автосохранение Office при запущенном агенте.

Локальный исполнитель сессий Ocean: управляет Docker, scoped FUSE mount,
локальным native state и checkpoint через существующий Ocean ZFS client.
Backend вызывает mTLS API. Поддерживаются тестовый harness, технические PTY
сессии и нативный чат Codex, Claude Code и OpenCode.

**Основной Docker runtime, проверен 04.11.2026:** служба установлена и работает на `Ocean-agent-worker`
(`192.168.1.92:9443`). Полный test-v1 lifecycle через mTLS API, restore в новом
контейнере и реальные отказные сценарии проверены. Это лабораторный прототип;
нативные Codex/Claude Code/OpenCode добавлены 14.11.2026. Production recovery
живых процессов пока нет.

05.11.2026 отдельно установлен и проверен **rootless Podman trial** на порту
9444. Root контейнера отображается в непривилегированный UID worker. Основной
Docker runtime остаётся действующим. [Устройство и команды trial](docs/podman-trial.md).

## Быстрый старт

Python 3.12+, stdlib. Storage client берётся из отдельного Ocean ZFS v0.1,
без копирования storage authority в этот проект. Для worker нужны Docker,
`fuse3`, `python3-fusepy`/libfuse2, systemd и локально доступный pinned image.

```bash
python3 -W error::ResourceWarning -m unittest discover -v
PYTHONPATH="$PWD:../ocean-zfs" python3 -m ocean_node_agent.server --help
```

Установка на worker из подготовленной копии проекта, **после** настройки
сертификатов и проверки paths по [инструкции](docs/operations.md):

```bash
sudo python3 deploy/install.py --source "$PWD" \
  --config /etc/ocean-node-agent/agent.json
```

Пример без секретов: [examples/agent.json](examples/agent.json). Pinned image
сверен с локальным Docker image на worker и использован в реальных тестах.
API PKI отдельно от Storage PKI; Backend Storage key не переносится на worker.

На доверенном Storage/admin host с установленными обоими клиентскими пакетами:

```bash
PYTHONPATH="$PWD:/opt/ocean-zfs" python3 -m tests.smoke_vm \
  --storage-config /etc/ocean-zfs/clients/backend.json \
  --controller-config /etc/ocean-node-controller/controller.json
```

Ожидаемый результат runner: новая fixture, start → turn → quiesce → checkpoint →
finish → server revoke, затем новый epoch/container → restore → продолжение.
Он не удаляет проект. Команда выполнена успешно на Storage VM.

Дополнительные реальные проверки с доверенной машины с SSH-доступом:

```bash
python3 -m tests.faults_vm
python3 -m tests.security_vm
python3 -m tests.checkpoint_failure_vm
```

Runner использует SSH stdio bridge на Storage VM; постоянные Backend credentials
на worker не передаются. Инструкции подготовки bridge — в эксплуатации.

## Терминальные сессии MVP (14.11.2026)

[Запуск настоящих CLI, постоянный PTY, browser reconnect и остановка](docs/terminal-sessions.md).
Backend хранит UUID, тему, каталог и связь с проектом. Закрытие вкладки не
завершает CLI. Режим включается pinned image IDs в административной конфигурации
Node; основной test-v1 lifecycle сохраняется.

## Подготовленные CLI-контейнеры

Отдельные образы Codex CLI, Claude Code и OpenCode, сборка и реальные Docker
проверки — [containers/agents](containers/agents/README.md). Поддерживаются
terminal-v1 и chat-v1 RPC. Stopped chat-v1 возобновляется на том же Node;
checkpoint реальных CLI на Storage и перенос между Node пока не реализованы.

## Документация и помощь

[Срез документации и проверки 15.11.2026](docs/documentation-update-2026-11-15.md).

Состояние на 15.11.2026: Backend установлен отдельно на .93; основной runtime —
Docker 9443. Podman 9444 остаётся отдельным trial того же worker, без fallback.
Подробности новых RPC, проверок и ограничений — в документах ниже.

- [Подготовительный контракт Backend: grants, lease, inventory и logs](docs/backend-preparation.md).

- [Архитектура и границы доверия](docs/architecture.md).
- [Структура и развёртывание](docs/structure.md).
- [Действующий контракт Backend](docs/backend-contract.md).
- [Чат и вход по аккаунту](docs/chat-sessions.md).
- [Возобновление native сессии](docs/native-resume.md).
- [Изоляция ресурсной статистики](docs/resource-view.md).
- [Общее взаимодействие Storage, Node и Backend](docs/ocean-integration.md).
- [Lifecycle, checkpoint и recovery](docs/mechanisms/lifecycle.md).
- [Установка и эксплуатация](docs/operations.md).
- [Rootless Podman trial](docs/podman-trial.md).
- [Фактические проверки и ограничения](docs/test-report.md).
- [История и состояние Git](docs/diagrams/git.md).

Публикация: `Projects/Linux/Ocean/ocean-node-agent/` в Obsidian.
Сведения о назначенном сопровождающем пока отсутствуют. Изменения предлагайте
вместе с объяснением порядка stop/flush/commit и релевантными regression tests.
Commit/push автоматически не выполняются.

## CI

[Проверки GitHub Actions и ограничения доставки](docs/ci.md).

[Локальные Git hooks: подключение и проверки](docs/hooks.md).

## Нативный чат (14.11.2026)

`chat-v1` использует Codex app-server JSON-RPC, Claude Code stream-json и
OpenCode serve REST/SSE. По одной независимой CLI/container на сессию; закрытие
браузера не завершает агент. Backend хранит переписку в PostgreSQL и обслуживает
доставку независимо от WebSocket. [Протокол и эксплуатация](docs/chat-sessions.md).

85 unit tests прошли, в том числе pre-push hook 15.11.2026. Настоящие три CLI
проверены Docker runner на Node VM с детерминированным upstream.
`sudo PYTHONPATH=.:/opt/ocean-zfs python3 -m tests.chat_native_vm` запускает
настоящие CLI против тестового HTTP upstream: текст, image, shell tool и cancel.
Это проверка native протоколов; реальные модели не вызываются.

## Изоляция ресурсной статистики

`hide_host_metrics: true` включает LXCFS, отдельный OCI runtime и seccomp запрет
прямого sysinfo. Контейнер видит свои лимиты памяти/CPU и обобщённую CPU топологию.
[Установка, гарантии и результаты](docs/resource-view.md). CLI sandbox остаётся
выключенной; настройки внешнего контейнера применяются при его создании.
