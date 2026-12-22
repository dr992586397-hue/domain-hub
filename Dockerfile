FROM docker.m.daocloud.io/library/python:3.11-slim

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt -i https://pypi.tuna.tsinghua.edu.cn/simple

COPY app.py .
COPY providers ./providers
COPY templates ./templates

ENV DATA_DIR=/app/data
ENV TZ=Asia/Shanghai
EXPOSE 5000

CMD ["python", "app.py"]
