# Проверка защищённости перед v1.0.0

Дата проверки — 10 декабря 2026 года. HTTP-проверки выполнены через Flask test client с синтетическими данными. Для pytest использована SQLite в памяти. Схема локальной PostgreSQL отдельно проверена командой `flask --app app db check`.

| Проверка | Метод | Ожидаемый результат | Фактический результат | Тест |
| --- | --- | --- | --- | --- |
| Пациент и чужой план | Открыть URL плана под другим пациентом | HTTP 404, цель плана скрыта | HTTP 404, цель не выводится | `test_access.py::test_plan_visibility_and_staff_role_matrix_are_enforced` |
| Пациент и чужая заявка | Сверить личный список, открыть URL чужой заявки в разделе специалиста | В списке нет чужой причины, URL возвращает HTTP 403 | Причина отсутствует, HTTP 403 | `test_rehab_requests.py::test_patients_can_submit_and_view_only_their_own_requests` |
| Пациент и чужая бронь | POST отмены чужой брони с действительным CSRF-токеном | HTTP 404, владелец по-прежнему может отменить бронь | HTTP 404, отмена владельцем проходит | `test_equipment_bookings.py::test_catalog_booking_conflicts_availability_and_owner_access` |
| Реабилитолог и чужой план | Открыть URL плана под другим реабилитологом | HTTP 404, цель плана скрыта | HTTP 404, цель не выводится | `test_access.py::test_plan_visibility_and_staff_role_matrix_are_enforced` |
| POST без CSRF | Отправить запросы регистрации и выхода без токена | HTTP 400 | Оба запроса возвращают HTTP 400 | `test_auth.py::test_patient_registration_login_and_logout` |
| Экранирование HTML | Сохранить причину обращения с пустым тегом `script`, затем открыть список заявок | Разметка выводится как текст | В ответе присутствует `&lt;script&gt;&lt;/script&gt;`, исходного тега нет | `test_rehab_requests.py::test_patients_can_submit_and_view_only_their_own_requests` |
| Параметризация фильтров журнала | Отфильтровать существующее событие с апострофом, затем неизвестное значение с апострофом | Точное совпадение в первом случае, во втором журнал не выдаёт записи | Точное совпадение и отсутствие посторонних записей, оба запроса HTTP 200 | `test_admin.py::test_audit_filter_treats_quotes_as_data` |
| SQL-инъекция в поиске | Проверить наличие маршрута поиска в приложении | При наличии поиска ввод используется как данные | Маршрут поиска отсутствует | — |
| Шифрование шести полей | Прочитать телефон, паспорт, СНИЛС, диагноз, причину и комментарий прямым SQL, затем расшифровать Fernet | Значения в БД отличаются от исходных, расшифровка восстанавливает каждый оригинал | Проверено для всех шести полей на данных генератора | `test_seed.py::test_seed_encrypts_fields_in_storage` |
| Блокировка входа | Пять неверных паролей, затем правильный | HTTP 429 на шестой попытке, вход восстанавливается после окна блокировки | Блокировка и восстановление подтверждены | `test_access.py::test_login_is_rate_limited_by_username_and_ip_and_recovers` |
| Отзыв сессии | Вернуть прежнюю cookie после выхода | Сервер отклоняет сессию, `revoked_at` заполнен | Редирект на вход и запись отзыва в БД | `test_auth.py::test_patient_registration_login_and_logout` |
| Отказы в аудите | Запросить чужой план и выполнить POST без CSRF | Записи `access.denied` с `succeeded=False` | События найдены, для плана совпадает ID объекта | `test_access.py::test_plan_visibility_and_staff_role_matrix_are_enforced`, `test_auth.py::test_patient_registration_login_and_logout` |
| Атрибуты cookie | Войти по HTTPS в тестовом клиенте при включённом `Secure` | `Secure`, `HttpOnly`, `SameSite=Lax` | Все три атрибута присутствуют | `test_access.py::test_login_is_rate_limited_by_username_and_ip_and_recovers` |
