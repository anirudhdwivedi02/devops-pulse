FROM python:3.13-slim
WORKDIR /app
COPY app.py index.html ./
ENV APP_ENV=development PORT=8080 PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
EXPOSE 8080
CMD ["python", "-u", "app.py"]
