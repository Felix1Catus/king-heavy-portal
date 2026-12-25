"""Chat housekeeping: idle chats time out, old ones are deleted."""

from asgiref.sync import sync_to_async
from procrastinate.contrib.django import app

from . import limits, service


@app.periodic(cron="*/10 * * * *")
@app.task(name="chat.expire_chats", queueing_lock="expire_chats")
def expire_chats(timestamp: int):
    service.expire()


@app.periodic(cron="30 7 * * *")  # 02:30 or 03:30 in Jacksonville: the business is closed
@app.task(name="chat.purge", queueing_lock="purge", pass_context=True)
async def purge(context, timestamp: int):
    """Delete chats past retention (their leads stay) and month-old finished jobs."""
    await sync_to_async(service.purge)()
    await sync_to_async(limits.purge)()
    await context.app.job_manager.delete_old_jobs(nb_hours=720)
