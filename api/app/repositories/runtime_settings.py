from app.models import setting as setting_models
from sqlalchemy import select
from sqlalchemy.orm import Session


def get_settings(db: Session):
    return db.scalars(select(setting_models.Setting)).all()


def get_setting(db: Session, namespace: str):
    return db.scalars(
        select(setting_models.Setting)
        .where(setting_models.Setting.namespace == namespace)
        .limit(1)
    ).first()


def set_setting(db: Session, namespace: str, value: dict):
    setting = get_setting(db, namespace)
    if setting:
        setting.value = value
    else:
        setting = setting_models.Setting(namespace=namespace, value=value)
        db.add(setting)
    db.commit()
    db.refresh(setting)
    return setting


def delete_setting(db: Session, namespace: str):
    setting = get_setting(db, namespace)
    if setting:
        db.delete(setting)
        db.commit()
        return True
    return False
