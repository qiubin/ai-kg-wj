import oracledb
import sys
import json

def probe():
    try:
        connection = oracledb.connect(
            user="zysys",
            password="1",
            dsn="192.168.4.25:1521/ORCL"
        )
        cursor = connection.cursor()
        
        print("--- neo4j_node_relation TYPE / DATA_TYPE distinct ---")
        cursor.execute("SELECT TYPE, DATA_TYPE, COUNT(*) FROM zycdss.neo4j_node_relation GROUP BY TYPE, DATA_TYPE")
        for row in cursor:
            print(f"TYPE: {row[0]}, DATA_TYPE: {row[1]}, COUNT: {row[2]}")
            
        print("\n--- Example Relation ---")
        cursor.execute("SELECT NAME, TYPE, DATA_TYPE FROM zycdss.neo4j_node_relation WHERE ROWNUM <= 20")
        for row in cursor:
            print(f"NAME: {row[0]}, TYPE: {row[1]}, DATA_TYPE: {row[2]}")
            
        cursor.close()
        connection.close()
    except Exception as e:
        print("Error:", str(e))

if __name__ == '__main__':
    probe()
