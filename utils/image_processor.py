import os
import uuid
from PIL import Image
from werkzeug.utils import secure_filename

UPLOAD_FOLDER = 'static/uploads/previews'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}

def save_preview_image(file):
    if not file:
        return None

    if '.' in file.filename and file.filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS:
        # Генерируем уникальное имя файла
        ext = os.path.splitext(file.filename)[1]  # ".jpg"
        unique_filename = f"{uuid.uuid4()}{ext}"  # "550e8400-e29b-41d4-a716-446655440000.jpg"

        temp_path = os.path.join(UPLOAD_FOLDER, unique_filename)

        # Сохраняем оригинал
        file.save(temp_path)

        # Конвертируем в WebP
        webp_filename = os.path.splitext(unique_filename)[0] + '.webp'

        with Image.open(temp_path) as img:
            img.save(os.path.join(UPLOAD_FOLDER, webp_filename), 'WEBP')

        # Удаляем оригинал
        os.remove(temp_path)

        return webp_filename

    return None