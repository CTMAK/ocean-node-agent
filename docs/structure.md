# Структура и развёртывание

```text
ocean_node_agent/
  server.py       mTLS ingress, service identity, monitors, shutdown
  client.py       административный клиент Node API
  validation.py   versioned envelope, UUID, exact fields, paths
  service.py      порядок lifecycle, checkpoints и admission
  registry.py     локальные sessions/operations, flock, atomic private JSON
  runtime.py      фиксированные Docker argv, labels, FUSE process lifetime
  podman_runtime.py rootless CLI, разделение прав и ACL для trial
  fuse_identity.py проекция UID/GID существующего FUSE
  podman_trial.py  отдельная точка запуска API 9444
  storage.py      scoped существующий ocean_zfs.client и FUSE CLI
  native.py       test-v1 manifests, JSONL/SQLite backup и restore
  terminal.py     постоянный PTY и ограниченный буфер вывода
  chat.py         host-owned SQLite spool, ACK cursor и fingerprint команд
  chat_bridge.py  RO container adapter Codex/Claude/OpenCode и account login
  agent_settings.py приватный HOME, нативные конфиги и allowlist credential cache
  native_resume.py перенос native/spool/attachments в новый epoch через rename
  resource_view.py LXCFS/CPU topology, seccomp и Docker OCI policy
  harness.py      детерминированный контейнерный test-v1
  errors.py       стабильные безопасные коды ошибок
  diagnostics.py  JSON события, trace/operation IDs и ограничение частоты
deploy/
  install.py                  повторяемая установка на worker
  install_podman_trial.py      отдельная установка trial без миграции Docker
  provision_api_pki.py        отдельный тестовый PKI на admin host
  ocean-node-agent.service    systemd служба
  resource-view.py            OCI policy hook без grant credentials
  ocean-resource-runc         обёртка внешнего runc runtime
  resource-seccomp.json       закреплённая политика syscall
examples/                     configs без секретов
tests/
  test_lifecycle.py           подменённые runtime/Storage и настоящая SQLite
  test_backend_preparation.py lease, повторы, recovery и авторизация inventory
  lease_vm.py                короткие TTL: renewal, expiry и revoke на VM
  test_security.py            argv/identity/backup regression tests
  smoke_vm.py                 полный API lifecycle на Storage VM
  rpc_bridge.py               SSH stdio client на Storage VM, не служба
  faults_vm.py                реальные container/FUSE/lease/network/restart faults
  security_vm.py              Docker policy, cleanup, чужие labels
  checkpoint_failure_vm.py    реальный ZFS quota отказ checkpoint
  tls_vm.py                   wrong CN и TLS 1.2 negative tests
  test_podman.py              unit проверки launcher и проекции UID
  podman_vm.py                реальные UID/secrets/cgroup/fault проверки
docs/                         контракт, эксплуатация, результаты, Mermaid
```

## Границы ответственности и основные типы

[Service](../ocean_node_agent/service.py) связывает эффекты в порядке,
описанном [механизмом](mechanisms/lifecycle.md), но не реализует Storage authority.
[Registry](../ocean_node_agent/registry.py) владеет локальными SQLite records и
operation journal. [Runtime](../ocean_node_agent/runtime.py) владеет только
собственными labelled контейнерами, дочерними FUSE processes и unmount.
[Storage](../ocean_node_agent/storage.py) использует внешний Client; grant
administration отсутствует. Native functions знают ровно test-v1, не переводят
другие harness в единый формат. [Client](../ocean_node_agent/client.py) вызывает
Node API; TLS paths из его конфига не пересылаются в контейнер.

## Развёртывание

Worker: Node source `/opt/ocean-node-agent`, отдельный Storage client
`/opt/ocean-zfs`, private config `/etc/ocean-node-agent`, state
`/var/lib/ocean-node-agent`. Host systemd/root → локальный Docker daemon и FUSE.
Node API порт 9443, Storage порт 8443; оба TLS 1.3 + client cert. Контейнерная
сеть `none` у test-v1 и bridge у CLI; host PID/network отсутствуют, rootfs RO. Подробнее в
[эксплуатации](operations.md). Служба установлена и проверена на worker.

## Основной сценарий

Порядок API вызовов — [Backend contract](backend-contract.md), взаимодействия —
[Sequence](architecture.md). На Storage VM запускается только административный
тестовый клиент; действующий Backend находится отдельно на .93. В Ocean ZFS добавлены подготовительные RPC; Storage authority на Node не переносилась.

Rootless trial использует отдельные source/config/state directories и user
manager. Владение ресурсами и команды — [в описании trial](podman-trial.md).

## Интеграционные дополнения

Service.inventory читает Registry.all, а Storage.lease вызывает scoped grant.lease.
Методы lease_update и guard сохраняют monotonic deadline и watchdog; token
не попадает в публичный inventory. wire-поля и ошибки — в
[контракте подготовки Backend](backend-preparation.md).

Административный max_sessions имеет default 1; на основном стенде настроено 3. Finished/RecoveryRequired не
занимают execution slot, но сохранённые диагностические ресурсы занимают диск.
Это не динамический scheduler и не учёт свободного диска.
