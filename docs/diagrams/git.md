# Состояние Git

04.11.2026 повторный `git rev-parse --show-toplevel` вернул
`fatal: not a git repository`. После изменения среды `.git` в рабочей папке
отсутствует; в первом запуске она была управляемой недоступной заглушкой.
История/refs отсутствуют, Git PNG не генерировался и не публиковался.
Фиктивный граф, git init и commit/push не создавались.

После предоставления настоящего Git checkout применить процедуру
project-architecture: скопировать штатный render_git_overview.py и requirements,
сгенерировать docs/diagrams/generated/git-overview.png, проверить ненулевой размер
и декодирование, опубликовать исходники и PNG через Obsidian MCP. Сейчас этот шаг
неприменим из-за отсутствия Git-репозитория.
