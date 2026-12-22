# Эрчим хүчний web dashboard

Симуляцийн эх сурвалж: https://github.com/MaxFletcher006/num_building_8_digital_twin_simulation (commit 81e6c32)

- Хуудас: серверийг ердийн журмаар асаагаад `/energy/` хаягаар нээнэ.
- Код: `frontend/energy/`. Компьютер удирдах системийн файлд өөрчлөлт оруулаагүй.
- Удирдлагын системээс зөвхөн `GET /api/pcs`, `GET /api/rooms` уншина. Тушаал илгээдэггүй.
- Симуляцийн тооцоолол нэвтрэхгүйгээр харагдана. Компьютерын төлөв нэвтэрсэн үед л харагдана.

## Өгөгдөл шинэчлэх

CSV эсвэл хэмжилт өөрчлөгдвөл notebook-ийг ажиллуулж `web_data/`-г шинэчлээд:

    python simulation/build_dashboard_data.py

Скрипт нь notebook-ийн дүнтэй тулгаж шалгаад `frontend/energy/data.json`-г үүсгэнэ.
