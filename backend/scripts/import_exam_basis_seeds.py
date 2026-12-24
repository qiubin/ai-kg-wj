"""
批量导入ExamBasis种子数据到知识图谱
用途：一次性导入心电图、影像学等检查所见，避免LLM抽取遗漏

使用方法：
  python import_exam_basis_seeds.py  # 使用默认文件 data/exam_basis_minimal.json
  python import_exam_basis_seeds.py --file data/exam_basis_ecg_complete.json  # 指定文件
"""
import json
import sqlite3
import sys
import argparse
from pathlib import Path
from datetime import datetime

# 数据库路径
DB_PATH = Path(__file__).parent.parent / "data" / "sqlite" / "zoe_cdss_knowledge.db"
DEFAULT_SEED_FILE = Path(__file__).parent.parent / "data" / "exam_basis_minimal.json"

def parse_args():
    """解析命令行参数"""
    parser = argparse.ArgumentParser(
        description='导入ExamBasis种子数据到知识图谱',
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
示例：
  python import_exam_basis_seeds.py
  python import_exam_basis_seeds.py --file data/exam_basis_ecg_complete.json
  python import_exam_basis_seeds.py -f data/exam_basis_imaging.json
        """
    )
    parser.add_argument(
        '--file', '-f',
        default=str(DEFAULT_SEED_FILE),
        help=f'种子数据文件路径 (默认: {DEFAULT_SEED_FILE})'
    )
    return parser.parse_args()

def generate_node_id(name: str) -> str:
    """生成节点ID"""
    import hashlib
    return f"kg_node_{hashlib.md5(f'ExamBasis_{name}'.encode()).hexdigest()[:12]}"

def import_exam_basis_seeds(seed_file_path):
    """导入ExamBasis种子数据"""
    
    # 1. 读取种子数据
    seed_file = Path(seed_file_path)
    if not seed_file.exists():
        print(f"❌ 错误：种子文件不存在：{seed_file}")
        return False
    
    print(f"📄 读取种子文件: {seed_file}")
    try:
        with open(seed_file, 'r', encoding='utf-8') as f:
            seeds = json.load(f)
    except json.JSONDecodeError as e:
        print(f"❌ JSON解析失败: {e}")
        return False
    
    if not isinstance(seeds, list):
        print(f"❌ 错误：种子数据必须是数组格式")
        return False
    
    print(f"📊 读取到 {len(seeds)} 个ExamBasis种子数据")
    
    # 2. 连接数据库
    if not DB_PATH.exists():
        print(f"❌ 错误：数据库不存在：{DB_PATH}")
        return False
    
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()
    
    try:
        # 3. 检查现有数据
        cursor.execute("SELECT COUNT(*) FROM kg_nodes WHERE label='ExamBasis' AND status='active'")
        existing_count = cursor.fetchone()[0]
        print(f"📈 数据库中现有 {existing_count} 个ExamBasis节点")
        
        # 4. 批量插入（忽略重复）
        now = datetime.now().isoformat()
        inserted = 0
        skipped = 0
        
        for seed in seeds:
            if 'name' not in seed or 'code' not in seed:
                print(f"⚠️  跳过无效数据: {seed}")
                continue
            
            node_id = generate_node_id(seed['name'])
            
            try:
                cursor.execute("""
                    INSERT INTO kg_nodes (
                        id, label, name, dict_term_code, 
                        status, quality_score, created_at, modified_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    node_id,
                    'ExamBasis',
                    seed['name'],
                    seed['code'],
                    'active',
                    0.90,  # 种子数据默认质量分
                    now,
                    now
                ))
                inserted += 1
                category_info = f" ({seed['category']})" if 'category' in seed else ""
                print(f"  ✓ 插入: {seed['name']} (code={seed['code']}){category_info}")
            except sqlite3.IntegrityError:
                skipped += 1
                print(f"  - 跳过: {seed['name']} (已存在)")
        
        # 5. 提交
        conn.commit()
        
        # 6. 验证
        cursor.execute("SELECT COUNT(*) FROM kg_nodes WHERE label='ExamBasis' AND status='active'")
        final_count = cursor.fetchone()[0]
        
        print("\n" + "="*70)
        print("✅ 导入完成:")
        print(f"  - 新插入: {inserted} 个")
        print(f"  - 已跳过: {skipped} 个")
        print(f"  - 最终总数: {final_count} 个ExamBasis节点")
        print("="*70)
        
        if inserted > 0:
            print("\n📌 下一步操作:")
            print("  1. 同步到CDSS: curl -X POST http://localhost:5185/api/business-sync/sync-entities")
            print("  2. 等待NLP预热完成（3-9分钟）")
            print("  3. 重新测试推荐接口")
        
        return True
        
    except Exception as e:
        conn.rollback()
        print(f"❌ 错误: {e}")
        import traceback
        traceback.print_exc()
        return False
    finally:
        conn.close()

if __name__ == "__main__":
    args = parse_args()
    success = import_exam_basis_seeds(args.file)
    sys.exit(0 if success else 1)
