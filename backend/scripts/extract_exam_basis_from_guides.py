"""从STEMI指南中正则提取检查所见词表（ExamBasis初始化）

用法：
    python scripts/extract_exam_basis_from_guides.py \\
        --input "C:/Users/lenovo/Desktop/知识生产书籍" \\
        --output "data/exam_basis_seeds.json"
"""
import argparse
import json
import re
from pathlib import Path
from collections import defaultdict


# 检查所见正则模式（心电图相关）
EXAM_BASIS_PATTERNS = [
    # ST段相关
    r'ST\s*[-－]?\s*段\s*抬高',
    r'ST\s*[-－]?\s*段\s*压低',
    r'ST\s*[-－]?\s*段\s*改变',
    r'ST\s*[-－]?\s*T\s*改变',
    
    # T波相关
    r'T\s*波\s*倒置',
    r'T\s*波\s*低平',
    r'T\s*波\s*改变',
    
    # Q波相关
    r'病理性\s*Q\s*波',
    r'异常\s*Q\s*波',
    r'Q\s*波\s*增宽',
    
    # PR段相关
    r'PR\s*[-－]?\s*段\s*压低',
    r'PR\s*[-－]?\s*段\s*延长',
    
    # QRS相关
    r'QRS\s*波\s*增宽',
    r'QRS\s*时限',
    
    # 节律相关
    r'窦性\s*心律',
    r'心房颤动',
    r'心律失常',
    r'室性\s*心动过速',
    
    # 传导阻滞
    r'房室传导阻滞',
    r'束支传导阻滞',
    r'左束支传导阻滞',
    r'右束支传导阻滞',
    
    # 其他
    r'低电压',
    r'电轴\s*偏移',
]


def normalize_finding(text: str) -> str:
    """归一化检查所见名称（去空格、统一连字符）"""
    # NFKC归一化
    import unicodedata
    text = unicodedata.normalize('NFKC', text)
    # 去除空格
    text = re.sub(r'\s+', '', text)
    # 统一连字符
    text = text.replace('－', '-')
    return text


def extract_from_text(text: str) -> dict[str, int]:
    """从文本中提取检查所见及其出现频次"""
    findings = defaultdict(int)
    
    for pattern in EXAM_BASIS_PATTERNS:
        for match in re.finditer(pattern, text, re.IGNORECASE):
            raw = match.group(0)
            normalized = normalize_finding(raw)
            findings[normalized] += 1
    
    return findings


def extract_from_pdfs(input_dir: Path) -> list[dict]:
    """从PDF目录提取检查所见（使用已解析的文本）"""
    from app.core.config import get_settings
    from app.core.database import Database
    
    settings = get_settings()
    db = Database(settings)
    
    # 查询已解析的STEMI相关文档
    with db.get_connection() as conn:
        rows = conn.execute("""
            SELECT id, title, content 
            FROM documents 
            WHERE title LIKE '%心肌梗死%' OR title LIKE '%STEMI%'
            ORDER BY created_at DESC
        """).fetchall()
    
    if not rows:
        print(f"未找到已解析的STEMI文档，将直接扫描文件夹")
        return extract_from_folder(input_dir)
    
    all_findings = defaultdict(int)
    
    for row in rows:
        print(f"处理文档: {row['title']}")
        content = row['content'] or ""
        findings = extract_from_text(content)
        for name, count in findings.items():
            all_findings[name] += count
    
    # 转换为列表，按频次排序
    result = [
        {
            "code": name.lower().replace('-', ''),  # code: st段抬高
            "name": name,
            "frequency": count,
            "category": "exam_basis"
        }
        for name, count in sorted(all_findings.items(), key=lambda x: -x[1])
    ]
    
    return result


def extract_from_folder(input_dir: Path) -> list[dict]:
    """直接从文件夹扫描TXT文件（PDF未解析时的fallback）"""
    all_findings = defaultdict(int)
    
    txt_files = list(input_dir.glob("*.txt"))
    if not txt_files:
        print(f"警告: {input_dir} 中未找到TXT文件")
        return []
    
    for txt_file in txt_files:
        print(f"扫描文件: {txt_file.name}")
        try:
            text = txt_file.read_text(encoding='utf-8', errors='ignore')
            findings = extract_from_text(text)
            for name, count in findings.items():
                all_findings[name] += count
        except Exception as e:
            print(f"读取失败 {txt_file}: {e}")
    
    result = [
        {
            "code": name.lower().replace('-', ''),
            "name": name,
            "frequency": count,
            "category": "exam_basis"
        }
        for name, count in sorted(all_findings.items(), key=lambda x: -x[1])
    ]
    
    return result


def main():
    parser = argparse.ArgumentParser(description='从STEMI指南提取检查所见词表')
    parser.add_argument('--input', required=True, help='指南PDF文件夹路径')
    parser.add_argument('--output', required=True, help='输出JSON文件路径')
    
    args = parser.parse_args()
    input_dir = Path(args.input)
    output_file = Path(args.output)
    
    if not input_dir.exists():
        print(f"错误: 输入目录不存在 {input_dir}")
        return
    
    print(f"从 {input_dir} 提取检查所见...")
    findings = extract_from_pdfs(input_dir)
    
    if not findings:
        print("未提取到任何检查所见")
        return
    
    # 保存结果
    output_file.parent.mkdir(parents=True, exist_ok=True)
    with open(output_file, 'w', encoding='utf-8') as f:
        json.dump(findings, f, ensure_ascii=False, indent=2)
    
    print(f"\n提取完成！")
    print(f"- 总计: {len(findings)} 个检查所见")
    print(f"- 输出: {output_file}")
    print(f"\nTOP 10:")
    for item in findings[:10]:
        print(f"  {item['name']:20s} (出现{item['frequency']:3d}次)")


if __name__ == '__main__':
    main()
