FROM python:3.12-slim
RUN pip install --no-cache-dir "radicale>=3.2" "passlib[bcrypt]" "bcrypt<4.1"
EXPOSE 5232
CMD ["radicale", "--config", "/config/config"]
