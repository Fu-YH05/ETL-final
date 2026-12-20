FROM spark:4.0.1-scala2.13-java17-python3-ubuntu

USER root
RUN python3 -m pip install --no-cache-dir -i https://pypi.tuna.tsinghua.edu.cn/simple 'psycopg[binary]' 'neo4j==5.28.2'
WORKDIR /opt/etl
ENV PYTHONPATH=/opt/etl:/opt/spark/python:/opt/spark/python/lib/py4j-0.10.9.9-src.zip