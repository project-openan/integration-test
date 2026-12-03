import psycopg2

conn = psycopg2.connect(host='127.0.0.1', port=5432, dbname='postgres', user='postgres')
cur = conn.cursor()
cur.execute('SELECT datname FROM pg_database')
print('databases:', [r[0] for r in cur.fetchall()])
cur.execute("SELECT tablename FROM pg_tables WHERE schemaname='public'")
print('postgres db tables:', [r[0] for r in cur.fetchall()])
conn.close()
