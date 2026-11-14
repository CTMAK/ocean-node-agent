# Возобновление нативной сессии

Stopped chat-v1 с подтверждённым fencing возобновляется на прежнем Node.
Backend выдаёт новый grant/epoch для того же session UUID и directory scope.
Directory locks, capacity и проверка владельца сохраняются. Запуск при занятой
папке отклоняется; работающая чужая/другая сессия автоматически не останавливается.

Node принимает from_epoch только для своего Stopped chat record с совпадающими
owner, agent, native ID и последовательным epoch. Native HOME, вложения и
host-owned chat spool перемещаются rename в новый epoch после остановки процесса.
Агентские symlinks не обходятся, файлы не копируются. Spool сохраняет SQLite
sequence, поэтому encrypted Backend history продолжается без сброса cursor.
Pending turns при завершении процесса получают durable terminal event.

Codex thread/resume, Claude --resume и OpenCode existing session продолжают
тот же native диалог. ready содержит epoch, чтобы история старого ready не
включала ввод раньше нового процесса. Если локальное состояние исчезло, запуск
завершается ошибкой с сохранением истории; пустой диалог под видом старого не
создаётся. Автоматическая миграция между Node и аварийный live restore не заявлены.

В VM runner все три CLI сохранили native thread ID, прежний контекст в запросе
к тестовой модели и монотонный spool при смене epoch 1→2. Проверка выполнялась
с hide_host_metrics=true, outer OCI policy и локальным upstream fixture, без
платной модели и без FUSE. Полный deployed API/FUSE сценарий фиксируется отдельно.
[Native results](test-results/resume-native-2026-11-15.json).
