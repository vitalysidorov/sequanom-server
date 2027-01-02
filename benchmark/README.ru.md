# Инструменты воспроизведения тестов

[English](README.md) | [Последние результаты](oncology/sequanom_protected_20261227/README.ru.md)

Измерения скорости и точности защищённой версии от 27 декабря 2026. Сохранены скрипты эталонной проверки, исходные манифесты и сырые результаты. Требуются Linux/WSL, Python 3, Docker Compose v2; подготовка данных описана [здесь](../data/README.ru.md). Используйте новые выходные директории и уникальное имя тестового проекта. Если закреплённые данные уже существуют, проверьте их, не перезаписывайте.

В сохранённых каталогах на 100 000 SNV и смешанных целях присутствуют одни и те же пять SNV без эталонных меток, сигнатуры которых встречаются в противоположном контексте. Уточнённая валидация SNV отклоняет такие каталоги. Для воспроизведения архивных входов и измерений без изменений используйте тег v1.0.0 в изолированном окружении. Для новых экспериментов исключите неразличимые цели, зафиксируйте размер и контрольную сумму нового каталога и результаты новых замеров. Исходные измерения и контрольные суммы не изменены.

```bash
B=benchmark/oncology/sequanom_protected_20261227
S=dist/benchmark-inputs
I=data/reproduced/indel-inputs-20261227
P=data/reproduced/indel-panel-20261227
python3 data/prepare.py
python3 data/prepare.py --verify-only
python3 "$B/generate.py" --out "$S"
python3 "$B/run_real_mixed.py" prepare --inputs "$I"
python3 "$B/run_real_mixed.py" oracle --inputs "$I"
python3 "$B/run_indel_panel.py" prepare --mixed-inputs "$I" --inputs "$P"
python3 "$B/run_indel_panel.py" oracle --mixed-inputs "$I" --inputs "$P"
docker compose build app redis-gene
bash "$B/run_stack.sh" fresh-name "$S" dist/protected-new
# После остановки тестового сервиса - опциональный запуск MutScan.
conda create -p "$PWD/data/sources/tools/mutscan-env" --file data/fixtures/mutscan-conda-explicit.txt
bash "$B/run_mutscan.sh" "$PWD/data/sources/tools/mutscan-env/bin/mutscan" "$S" dist/mutscan-new
```

Сценарий работает только на loopback, создаёт временные учётные записи в игнорируемом dist, проверяет роли, запускает синтетику, фильтр Блума, обе реплики SNV, смешанные каталоги и отдельную панель INDEL, затем останавливает свой стенд. Не запускайте на рабочем каталоге. Сравните контрольные суммы и не перезаписывайте результаты.
