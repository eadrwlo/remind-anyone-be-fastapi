from pydantic_settings import BaseSettings
import logging

class Settings(BaseSettings):
    PROJECT_NAME: str = "Remind Anyone Backend"
    DATABASE_URL_PROD: str = ""   
    DATABASE_URL_DEV: str = ""
    
    # Google SSO (Optional for initial setup but good to have prepared)
    GOOGLE_CLIENT_ID: str = ""
    GOOGLE_CLIENT_SECRET: str = ""
    SECRET_KEY: str = "changethis"
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 30
    FREE_MAX_PENDING_OUTGOING_INVITATIONS: int = 100

    class Config:
        env_file = ".env"
        extra = "ignore"

settings = Settings()


logging.basicConfig(level=logging.INFO)