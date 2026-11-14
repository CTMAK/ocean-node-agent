# Ограничение сведений о ресурсах хоста

Административный флаг `hide_host_metrics: true` включает отдельный runtime
`ocean-resource` для новых chat/terminal контейнеров. Это внешний Docker/OCI
режим; внутренняя sandbox Codex/Claude/OpenCode остаётся выключенной.

## Устройство

- Память, статистика CPU, uptime, loadavg, swap и diskstats читаются через RO
  LXCFS mounts. MemTotal и MemAvailable относятся к cgroup контейнера.
- CPU quota остаётся 1 CPU; affinity ограничивается одним доступным CPU.
  Сессии распределяются по доступным CPU. `/proc/cpuinfo` и CPU sysfs показывают
  один обобщённый виртуальный CPU без модели/топологии хоста.
- Cgroup namespace явно private. Остальные namespaces, readonly root, UID 1000,
  cap-drop ALL и no-new-privileges сохраняются.
- Seccomp основан на pinned Moby default-deny profile; sysinfo запрещён, чтобы
  прямой syscall не возвращал память/uptime хоста. Некоторые библиотечные
  функции вместо общего объёма памяти возвращают 0/ошибку; cgroup/proc дают лимит.
- Маленький runc wrapper добавляет maskedPaths для zoneinfo, buddyinfo, vmstat,
  PSI, interrupts, schedstat, slabinfo и block/DMI/kernel sysfs. Он проверяет
  UID, readonly root, no-new-privileges, bounding capabilities и default-deny
  seccomp, затем передаёт управление штатному `/usr/bin/runc`.
- Отсутствие LXCFS, runtime alias или приватных policy files блокирует запуск
  защищённых контейнеров. Fallback к показу host metrics не используется.

Наблюдаемый лимит chat — 1 GiB, terminal — 2 GiB согласно прежним Docker quotas.
Файлы проекта, native HOME и авторизация не меняют своих storage bindings.
Это ограничение стандартных каналов ресурсной статистики, а не виртуальная
машина: ядро остаётся общим, uname, CPUID и косвенная оценка оборудования не
виртуализируются. Нельзя считать это полной неразличимостью хоста.

## Установка

На Node с Docker/runc, Python 3.12 и установленным `lxcfs`:

```bash
sudo python3 deploy/resource-view.py
```

Installer сохраняет backup Docker config, добавляет один runtime alias и делает
reload Docker, сохраняя существующие контейнеры. Default runtime других
контейнеров не меняется. LXCFS использует `-l --enable-cfs --enable-pidfd`.
Повторная установка с уже работающим LXCFS с другими flags требует отдельного
планового обновления этой службы; автоматического её рестарта нет.

После подготовки установить `hide_host_metrics: true` в agent.json и обновить
Node service. Уже созданные контейнеры требуют пересоздания: OCI/seccomp policy
и mount table не обновляются штатным Docker API на лету.

## Проверки на Node

[Docker probe](test-results/resource-view-probe-2026-11-15.json): MemTotal
1048576 kB, один CPU и affinity, sysinfo → EPERM, zoneinfo/PSI закрыты.
[Native CLI](test-results/resource-view-native-2026-11-15.json): Codex, Claude
и OpenCode выполнили текст/image/shell tool, смену модели и cancel; Claude и
OpenCode получили structured question answers. Upstream — локальная fixture,
workspace runner временный, без FUSE. Эти проверки не вызывают платные модели.

Unit tests проверяют masks, сохранение seccomp default-deny, unsafe policy
rejection, fixed RO mounts, CPU affinity и ожидание Docker attach startup.

## Источники

- [LXCFS](https://github.com/lxc/lxcfs); на Node установлен Ubuntu package 5.0.4-1.
- [Docker runtime registration/reload](https://docs.docker.com/reference/cli/dockerd/#runtime-options).
- Pinned Moby profile и SHA-256: deploy/resource-seccomp-source.json.
  Лицензия: deploy/resource-seccomp-LICENSE.txt.

Последняя проверка также возобновила все три native диалога с этой OCI policy;
[сохранение состояния](native-resume.md). Unit suite расширен до 81 теста.
