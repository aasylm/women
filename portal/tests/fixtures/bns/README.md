# Официальные файлы БНС для тестов

Получены 03.12.2026 со stat.gov.kz (динамические ряды) по адресам из `services/public_sources.py`:

| Файл | Адрес | Лист |
|---|---|---|
| gap.xlsx | https://stat.gov.kz/api/iblock/element/56385/file/ru/ — «Гендерный разрыв в оплате труда» | Лист1 |
| regional_wages.xlsx | https://stat.gov.kz/api/iblock/element/5676/file/ru/ — «Среднемесячная заработная плата по регионам (2010-2026гг.)» | период |
| workforce.xlsx | https://stat.gov.kz/api/iblock/element/102800/file/ru/ — «Рабочая сила» | Показатель |
| unemployment.xlsx | https://stat.gov.kz/api/iblock/element/102790/file/ru/ — «Уровень безработицы» | Показатель |

Файлы не изменены. Тесты сверяют контрольные ячейки и проверяют, что испорченная копия не публикуется.
Когда БНС обновит выпуск, новые файлы можно положить сюда и обновить контрольные значения в `tests/test_bns_real.py`.
