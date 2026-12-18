# Read by gunicorn from this folder, so the start command needs no flags.
#
# One process with several threads: a request that waits (an e-mail, a photo lookup, the database) no
# longer makes everyone else wait. One process on purpose: the request limits (api/throttling.py) are
# counted in memory, and a second process would keep its own count. Each thread holds its own database
# connection, and code that checks and then saves must lock the row first (select_for_update).
worker_class = "gthread"
workers = 1
threads = 8
