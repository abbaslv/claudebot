from aiogram import Router

from bot import approval
from bot.handlers import admin, chat, ops, projects, session, settings, start, wipe

router = Router(name="root")
router.include_router(start.router)
router.include_router(admin.router)
router.include_router(approval.router)
router.include_router(ops.router)
router.include_router(projects.router)
router.include_router(session.router)
router.include_router(settings.router)
router.include_router(wipe.router)
# chat's catch-all handler must be included last — it matches any non-/start
# message, so every specific command router above needs first refusal.
router.include_router(chat.router)
