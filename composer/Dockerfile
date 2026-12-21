FROM python:3.12.12-slim

RUN apt-get update && apt-get install -y --no-install-recommends git bash curl \
    && rm -rf /var/lib/apt/lists/*

ADD requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && pip check

# Copy a jupyterlab workspace into the image to set initial jupyter lab view. See `set-landing` for details.
COPY jupyter/ /root/.jupyter
COPY dli/composer/runtime/ /opt/course-runtime/
COPY Dockerfile /opt/course-runtime/Dockerfile

# Disable the extension manager to speed up JupyterLab load times.
COPY jupyter/overrides.json /usr/local/share/jupyter/lab/settings/overrides.json

# Use bash, make nicer
ENV SHELL=/bin/bash
COPY jupyter/bashrc /root/.bashrc

ADD assessment/assessment_helper /workspace/assessment_helper
COPY model-contract.json /workspace/model-contract.json
ENV PYTHONPATH=/opt/course-runtime:/workspace/assessment_helper

WORKDIR /workspace/dli

ADD entrypoint.sh /usr/local/bin
ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
