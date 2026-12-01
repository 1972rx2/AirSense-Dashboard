FROM python:3.12-slim
RUN pip install --no-cache-dir paho-mqtt==2.1.0 tzdata smbprotocol==1.16.0
WORKDIR /app
COPY app.py edf.py index.html ./
ENV AIRSENSE_INGRESS=1
CMD ["python", "-u", "app.py"]
