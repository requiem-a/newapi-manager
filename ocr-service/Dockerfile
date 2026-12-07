ARG OCR_BASE_IMAGE=public.ecr.aws/docker/library/python:3.11-slim-bookworm
FROM ${OCR_BASE_IMAGE}
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY service.py .
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
USER 10001:10001
EXPOSE 8017
CMD ["python", "service.py", "--host", "0.0.0.0", "--port", "8017"]
