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
  harness.py      детерминированный контейнерный test-v1
  errors.py       стабильные безопасные коды ошибок
deploy/
  install.py                  повторяемая установка на worker
  install_podman_trial.py      отдельная установка trial без миграции Docker
  provision_api_pki.py        отдельный тестовый PKI на admin host
  ocean-node-agent.service    systemd служба
examples/                     configs без секретов
tests/
  test_lifecycle.py           fake runtime/storage + настоящая SQLite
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
сеть `none`, host PID/network отсутствуют, rootfs RO. Подробнее в
[эксплуатации](operations.md). Служба установлена и проверена на worker.

## Основной сценарий

Порядок API вызовов — [Backend contract](backend-contract.md), взаимодействия —
[Sequence](architecture.md). На Storage VM запускается только административный
тестовый клиент: полноценный Backend **Planned**. Ocean ZFS code не изменялся.

Rootless trial использует отдельные source/config/state directories и user
manager. Владение ресурсами и команды — [в описании trial](podman-trial.md).
