from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


class DatabaseManager:
    def __init__(self, url: str) -> None:
        # The session zone is UTC whatever the server's default: now() and friends never read the host's zone.
        # pool_pre_ping: after a PostgreSQL restart the pool holds dead connections
        self.engine = create_async_engine(
            url,
            pool_pre_ping=True,
            connect_args={"server_settings": {"timezone": "UTC"}},
        )
        # Objects stay readable after commit: the entry point commits, then builds its reply from them
        self.session = async_sessionmaker(bind=self.engine, expire_on_commit=False)

    async def dispose(self) -> None:
        await self.engine.dispose()
