import os
from PIL import Image
from werkzeug.utils import secure_filename

UPLOAD_FOLDER = 'static/uploads/previews'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}

def save_preview_image(file):
    if not file:
        return None

    if '.' in file.filename and file.filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS:
        filename = secure_filename(file.filename)
        ext = os.path.splitext(filename)[1]
        webp_filename = os.path.splitext(filename)[0] + '.webp'

        # Сохраняем оригинальное изображение во временный путь
        temp_path = os.path.join(UPLOAD_FOLDER, filename)
        file.save(temp_path)

        # Открываем и конвертируем в WebP
        with Image.open(temp_path) as img:
            img.save(os.path.join(UPLOAD_FOLDER, webp_filename), 'WEBP')

        # Удаляем оригинал
        os.remove(temp_path)

        return webp_filename

    return None