from celery_app import celery_app


def test_celery_uses_project_queue_and_redis_prefix():
    """Worker и beat не должны пересекаться с Celery других проектов."""
    assert celery_app.conf.task_default_queue == "vrn-history.celery"
    assert celery_app.conf.task_default_exchange == "vrn-history.celery"
    assert celery_app.conf.task_default_routing_key == "vrn-history.celery"
    assert celery_app.conf.broker_transport_options["global_keyprefix"] == "vrn-history:celery:"
    assert (
        celery_app.conf.result_backend_transport_options["global_keyprefix"]
        == "vrn-history:celery:"
    )


def test_beat_routes_retraining_only_to_project_queue():
    schedule = celery_app.conf.beat_schedule[
        "retrain-recommendation-model-every-6-hours"
    ]
    assert schedule["options"]["queue"] == "vrn-history.celery"
    assert schedule["options"]["routing_key"] == "vrn-history.celery"
