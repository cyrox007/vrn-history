import os
from pathlib import Path
import uuid
from PIL import Image
from werkzeug.utils import secure_filename

UPLOAD_FOLDER = 'static/uploads/previews'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}

def save_preview_image(file):
    if not file:
        return None

    if '.' in file.filename and file.filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS:
        # Убедимся, что папка существует
        Path(UPLOAD_FOLDER).mkdir(parents=True, exist_ok=True)

        ext = os.path.splitext(file.filename)[1]
        unique_filename = f"{uuid.uuid4()}{ext}"
        temp_path = os.path.join(UPLOAD_FOLDER, unique_filename)

        file.save(temp_path)

        webp_filename = os.path.splitext(unique_filename)[0] + '.webp'
        with Image.open(temp_path) as img:
            img.save(os.path.join(UPLOAD_FOLDER, webp_filename), 'WEBP')

        os.remove(temp_path)
        return webp_filename

    return None