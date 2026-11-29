import logging
import logging.handlers
from os import getenv
from pathlib import Path
from datetime import datetime as dt

from dotenv import load_dotenv
load_dotenv()

class DebugLog:
    # GDPR: logs (with IP addresses in access logs) are kept LOG_RETENTION_DAYS days
    LOG_RETENTION_DAYS = 30

    def __init__(self, log_dir=getenv('LOGDIR', '/app/logs'), log_level=logging.DEBUG):
        self.fastapi_logger_error = logging.getLogger('uvicorn.error')
        self.fastapi_logger_error.setLevel(log_level)
        self.fastapi_logger_access = logging.getLogger('uvicorn.access')
        self.fastapi_logger_access.setLevel(log_level)
        self.logger = logging.getLogger('cuicuisine')
        self.logger.setLevel(log_level)
        self.isEnabled = True

        # Create the log directory if it doesn't exist
        logDir = Path(log_dir)
        logDir.mkdir(parents=True, exist_ok=True)

        # Old one-file-per-day logs (before the rotation): removed after the retention period
        limit = dt.now().timestamp() - self.LOG_RETENTION_DAYS * 86400
        for old in logDir.glob("cuicuisine_*.log"):
            if old.stat().st_mtime < limit:
                old.unlink(missing_ok=True)

        # One file per day, the oldest are deleted after LOG_RETENTION_DAYS
        file_handler = logging.handlers.TimedRotatingFileHandler(
            logDir.joinpath("cuicuisine.log"), when='midnight', backupCount=self.LOG_RETENTION_DAYS, encoding='utf-8')
        file_handler.setLevel(log_level)
        
        # Create a console handler
        console_handler = logging.StreamHandler()
        console_handler.setLevel(log_level)
        
        # Create a logging format
        formatter = logging.Formatter('[%(asctime)s] [%(levelname)s] %(message)s')
        file_handler.setFormatter(formatter)
        console_handler.setFormatter(formatter)
        
        # Add handlers to the logger
        self.fastapi_logger_error.addHandler(file_handler)
        self.fastapi_logger_access.addHandler(file_handler)
        self.logger.addHandler(file_handler)
        self.logger.addHandler(console_handler)

    def debug(self, message):
        self.logger.debug(message)
    
    def info(self, message):
        self.logger.info(message)
    
    def warning(self, message):
        self.logger.warning(message)
    
    def error(self, message):
        self.logger.error(message)
    
    def critical(self, message):
        self.logger.critical(message)


# Shared logger instance for import from other modules.
DEFAULT_LOG_LEVEL = logging.getLevelNamesMapping().get(getenv('LOGLEVEL', 'INFO'), logging.INFO)
log = DebugLog(log_level=DEFAULT_LOG_LEVEL)
