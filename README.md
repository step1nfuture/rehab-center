# Центр реабилитации

Курсовая работа по дисциплине ТиМП, направление 10.03.01 «Информационная безопасность». Тема «Разработка защищенной ИС в сфере "Центр реабилитации"».

## Структура

| Папка | Содержимое |
| --- | --- |
| app/blueprints | Маршруты Flask, сгруппированные по функциям. |
| app/models | Модели SQLAlchemy. |
| app/services | Логика планов восстановления, учёта тренажёров, шифрования и аудита. |
| app/templates | Шаблоны Jinja2. |
| app/static | Стили и другие ресурсы веб-клиента. |
| tests | Автоматические тесты. |
| scripts | Вспомогательные скрипты, включая генерацию синтетических записей. |
| docs | Утверждённые требования, схемы и материалы курсовой. |

## Среда разработки

Откройте корневую папку проекта в PyCharm. В Windows выберите интерпретатор .venv\Scripts\python.exe. Если окружение нужно создать заново, выполните команды в PowerShell из корня проекта при установленном Python 3.11+.

```powershell
py -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
```

## База данных

Создайте пустую базу PostgreSQL, скопируйте `.env.example` в `.env` и заполните
`DATABASE_URL`. Сохраните выведенные значения в `SECRET_KEY` и `FERNET_KEY`.
Сохраняйте этот ключ между запусками, иначе существующие записи не расшифруются.

```powershell
Copy-Item .env.example .env
.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_hex(32))"
.\.venv\Scripts\python.exe -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

Примените начальную миграцию после настройки `.env`.

```powershell
.\.venv\Scripts\python.exe -m flask --app app db upgrade
.\.venv\Scripts\python.exe -m flask --app app db current
```

Для запрета пересекающихся бронирований миграция использует расширение
`btree_gist`. Если у пользователя базы нет прав на его создание, расширение
должен включить администратор базы. Соседние брони могут соприкасаться границами.

`EncryptedString` шифрует телефон, паспорт, СНИЛС, диагноз и комментарий о
прогрессе при записи через ORM и расшифровывает при чтении. Показатели прогресса
хранятся как JSON. Для демонстрации используйте синтетические данные.

## Запуск приложения

Если для проекта уже подготовлена переносимая копия PostgreSQL в `instance/`,
запустите её из корня проекта.

```powershell
.\instance\postgres-runtime\package\native\bin\pg_ctl.exe -D .\instance\postgres-data -l .\instance\postgres.log -w start
```

```powershell
.\.venv\Scripts\python.exe -m flask --app app run
```

Главная страница доступна по адресу http://127.0.0.1:5000/.

Чтобы остановить переносимый PostgreSQL после работы, выполните:

```powershell
.\instance\postgres-runtime\package\native\bin\pg_ctl.exe -D .\instance\postgres-data -m fast -w stop
```

## Тесты

```powershell
.\.venv\Scripts\python.exe -m pytest
```
