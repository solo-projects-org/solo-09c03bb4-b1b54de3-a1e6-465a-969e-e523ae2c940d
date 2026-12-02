FROM python:3.12-slim

WORKDIR /srv

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY tripcheck ./tripcheck

EXPOSE 8000
CMD ["python", "-m", "tripcheck.app"]
