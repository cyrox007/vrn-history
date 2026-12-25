from celery_app import celery_app


@celery_app.task(name='archive.ocr.process_one', ignore_result=True)
def process_archive_ocr():
    from database import SessionFactory
    from services.archive_ocr import process_one
    process_one(SessionFactory)
