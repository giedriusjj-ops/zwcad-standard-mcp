from enum import Enum

class PermissionLevel(str, Enum):
    READ = "read"
    OPEN = "open"
    MODIFY = "modify"
    DELETE = "delete"
    SAVE = "save"
