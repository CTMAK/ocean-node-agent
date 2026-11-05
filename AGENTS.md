# Инструкции для агентов

Начинай с [README.md](README.md), где находятся назначение и индекс документации.
Изучи точный контракт соседнего `../ocean-zfs` перед изменением интеграции.
Node не получает Storage Backend certificate и не выполняет grant administration.
Не расширяй FUSE в полноценную файловую систему. Сохраняй staging при неизвестном
исходе записи. Не выдавай unit tests с fake runtime за проверки Docker/FUSE/ZFS.
Документация Obsidian: `Projects/Linux/Ocean/ocean-node-agent/`, только через MCP.
Не публикуй credentials. Не выполняй commit/push автоматически. Не меняй Proxmox,
не форматируй диски, не удаляй существующие проекты.
