from .common import ONLINE_SHOP_STAGE


if ONLINE_SHOP_STAGE == "production":
    from .production import *
else:
    from .development import *
