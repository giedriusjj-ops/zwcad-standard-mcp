import logging
from collections import deque
from datetime import datetime

logger = logging.getLogger("zwcad_standard_mcp.audit")

# Bounded so a long-running server cannot grow without limit.
_logs = deque(maxlen=1000)


def record(operation, permission, result):
    entry = {
        "time": datetime.now().isoformat(),
        "operation": operation,
        "permission": permission,
        "result": result,
    }
    _logs.append(entry)
    logger.info("permission_decision operation=%s permission=%s result=%s", operation, permission, result)


def history():
    return list(_logs)
