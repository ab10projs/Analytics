run celery first
celery -A consumer.celery_app worker --loglevel=INFO --pool=threads --concurrency=4