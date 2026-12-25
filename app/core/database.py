from sqlmodel import SQLModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
from sqlalchemy.orm import sessionmaker
from app.core.config import settings

DATABASE_URL = settings.DATABASE_URL_PROD if settings.DATABASE_URL_PROD else settings.DATABASE_URL_DEV
engine = create_async_engine(DATABASE_URL, echo=False, future=True)

async def init_db():
    async with engine.begin() as conn:
        # await conn.run_sync(SQLModel.metadata.drop_all)
        await conn.run_sync(SQLModel.metadata.create_all)
        if conn.dialect.name == "postgresql":
            await conn.execute(
                text("ALTER TABLE reminder ADD COLUMN IF NOT EXISTS last_reminded_at TIMESTAMPTZ")
            )
            await conn.execute(
                text("ALTER TABLE reminder ADD COLUMN IF NOT EXISTS attachment_photo TEXT")
            )
            await conn.execute(
                text("ALTER TABLE reminder ADD COLUMN IF NOT EXISTS completion_photo TEXT")
            )
            await conn.execute(
                text(
                    "ALTER TABLE friendship ADD COLUMN IF NOT EXISTS status VARCHAR(16) NOT NULL DEFAULT 'Accepted'"
                )
            )
            await conn.execute(
                text(
                    'ALTER TABLE friendship ADD COLUMN IF NOT EXISTS removed_by INTEGER REFERENCES "user"(id)'
                )
            )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_friendship_user_status_created "
                "ON friendship (user_id, status, created_at DESC)"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_friendship_friend_status_created "
                "ON friendship (friend_id, status, created_at DESC)"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_reminder_creator_status_due "
                "ON reminder (creator_id, status, due_date)"
            )
        )
        await conn.execute(
            text(
                "CREATE INDEX IF NOT EXISTS ix_reminder_recipient_status_due "
                "ON reminder (recipient_id, status, due_date)"
            )
        )

async def get_session() -> AsyncSession:
    async_session = sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False
    )
    async with async_session() as session:
        yield session
