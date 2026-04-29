from app.config import AppConfig
from app.file_storage import FileStorage
from app.logging_utils import configure_logging
from app.openai_parser import OpenAIExpenseParser
from app.orchestrator import ExpenseOrchestrator
from app.state_store import TelegramStateStore
from app.supabase_writer import SupabaseExpenseWriter
from app.telegram_handler import TelegramHandler


def main() -> None:
    config = AppConfig.from_env()
    config.ensure_runtime_directories()
    configure_logging(config.log_level, config.log_file)

    state_store = TelegramStateStore(
        state_file=config.state_file,
        duplicate_cache_size=config.duplicate_cache_size,
    )
    telegram_handler = TelegramHandler(
        bot_token=config.telegram_bot_token,
        poll_timeout_seconds=config.telegram_poll_timeout_seconds,
    )
    file_storage = FileStorage(base_dir=config.storage_dir)
    openai_parser = OpenAIExpenseParser(
        api_key=config.openai_api_key,
        model=config.openai_model,
    )
    supabase_writer = SupabaseExpenseWriter(
        supabase_url=config.supabase_url,
        supabase_key=config.supabase_key,
        fixed_user_id=config.supabase_user_id,
    )

    orchestrator = ExpenseOrchestrator(
        config=config,
        telegram_handler=telegram_handler,
        file_storage=file_storage,
        openai_parser=openai_parser,
        supabase_writer=supabase_writer,
        state_store=state_store,
    )
    orchestrator.run_forever()


if __name__ == "__main__":
    main()

