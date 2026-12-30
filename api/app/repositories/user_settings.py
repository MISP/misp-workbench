from app.models import user_setting as user_settings_models
from sqlalchemy import delete, select
from sqlalchemy.orm import Session


def get_user_settings(db: Session, user_id: str):
    return db.scalars(
        select(user_settings_models.UserSetting).where(
            user_settings_models.UserSetting.user_id == user_id
        )
    ).all()

def get_user_setting(db: Session, user_id: int, namespace: str):
    return db.scalars(
        select(user_settings_models.UserSetting)
        .where(user_settings_models.UserSetting.user_id == user_id)
        .where(user_settings_models.UserSetting.namespace == namespace)
        .limit(1)
    ).first()


def set_user_setting(db: Session, user_id: str, namespace: str, value: dict):
    setting = get_user_setting(db, user_id, namespace)
    if setting:
        setting.value = value
    else:
        setting = user_settings_models.UserSetting(user_id=user_id, namespace=namespace, value=value)
    
    db.add(setting)
    db.commit()
    db.refresh(setting)
    
    return setting


def delete_user_setting(db: Session, user_id: str, namespace: str):
    db.execute(
        delete(user_settings_models.UserSetting).filter_by(
            user_id=user_id, namespace=namespace
        )
    )
    db.commit()
