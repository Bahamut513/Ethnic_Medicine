import mysql.connector
from mysql.connector import Error
import os
from dotenv import load_dotenv
import re  # 用于正则表达式提取数字，生成顺序ID

# 加载 .env 里的配置
load_dotenv()

def get_db_connection():
    """
    专门负责连接数据库的函数
    """
    try:
        connection = mysql.connector.connect(
            host=os.getenv('DB_HOST'),
            user=os.getenv('DB_USER'),
            password=os.getenv('DB_PASSWORD'),
            database=os.getenv('DB_NAME')
        )
        return connection
    except Error as e:
        print(f"数据库连接失败: {e}")
        return None

# ==========================================
# 1. 用户管理模块 (User Management)
# ==========================================

def query_all_users():
    """测试用：查询所有用户"""
    conn = get_db_connection()
    if conn:
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM Sys_User")
        result = cursor.fetchall()
        cursor.close()
        conn.close()
        return result
    return []

def get_user_by_username(username):
    """根据用户名查找用户 (用于登录验证)"""
    conn = get_db_connection()
    if conn:
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM Sys_User WHERE Username = %s", (username,))
        user = cursor.fetchone()
        cursor.close()
        conn.close()
        return user
    return None

def get_user_by_id(user_id):
    """根据ID查找用户 (用于 Flask-Login 记住用户状态)"""
    conn = get_db_connection()
    if conn:
        cursor = conn.cursor(dictionary=True)
        cursor.execute("SELECT * FROM Sys_User WHERE UserID = %s", (user_id,))
        user = cursor.fetchone()
        cursor.close()
        conn.close()
        return user
    return None

def add_user(username, password, real_name, role='Student'):
    """注册新用户"""
    conn = get_db_connection()
    if conn:
        cursor = conn.cursor()
        try:
            sql = "INSERT INTO Sys_User (Username, Password, RealName, Role) VALUES (%s, %s, %s, %s)"
            cursor.execute(sql, (username, password, real_name, role))
            conn.commit()
            return True
        except Exception as e:
            print(f"注册失败: {e}")
            conn.rollback()
            return False
        finally:
            cursor.close()
            conn.close()
    return False

# ==========================================
# 2. 植物与辅助逻辑模块 (Plant & Helpers)
# ==========================================

def generate_next_plant_id(cursor):
    """
    生成 P-0001, P-0002 这种顺序ID
    (带智能防冲突检测，专治 ID 格式不统一导致的排序错误)
    """
    # 1. 尝试按字符串顺序找最大的 ID
    cursor.execute("SELECT PlantID FROM Plant_Species ORDER BY PlantID DESC LIMIT 1")
    result = cursor.fetchone()
    
    if not result:
        next_num = 1
    else:
        last_id = result['PlantID']
        # 提取数字，防止 P-XXX 格式混乱
        match = re.search(r'\d+', last_id)
        if match:
            next_num = int(match.group()) + 1
        else:
            next_num = 1
    
    # 2. 【核心修改】死循环检测：如果算出来的 ID 已经被占用了，就自动 +1
    while True:
        candidate_id = f"P-{next_num:04d}"
        
        # 问问数据库：这个 ID 有人占了吗？
        cursor.execute("SELECT 1 FROM Plant_Species WHERE PlantID = %s", (candidate_id,))
        if not cursor.fetchone():
            # 没人占，说明可用！
            return candidate_id
        
        # 查到了，说明冲突！自动尝试下一个
        # print(f"自动避让：ID {candidate_id} 已存在，尝试下一个...") 
        next_num += 1

def get_or_create_plant(chinese_name, latin_name=None, family=None):
    """
    智能植物关联逻辑：
    1. 查名字，有则返回现有ID。
    2. 无则新建（前提：必须提供科名和拉丁名，否则拒绝创建）。
    """
    conn = get_db_connection()
    if not conn: return None
    cursor = conn.cursor(dictionary=True)
    
    try:
        # 1. 查询是否存在
        cursor.execute("SELECT PlantID FROM Plant_Species WHERE ChineseName = %s", (chinese_name,))
        res = cursor.fetchone()
        if res:
            return res['PlantID']
        
        # 2. 不存在，且信息不全 -> 拒绝创建 (返回 None)
        if not latin_name or not family:
            return None 
            
        # 3. 不存在，且信息全 -> 创建新植物
        new_id = generate_next_plant_id(cursor)
        cursor.execute(
            "INSERT INTO Plant_Species (PlantID, ChineseName, LatinName, Family) VALUES (%s, %s, %s, %s)",
            (new_id, chinese_name, latin_name, family)
        )
        conn.commit()
        return new_id
    except Exception as e:
        print(f"植物处理失败: {e}")
        conn.rollback()
        return None
    finally:
        cursor.close()
        conn.close()

def process_collectors(specimen_id, collector_str, cursor):
    """
    处理多对多采集人：
    输入: "冯景秋, 李媚"
    操作: 拆分名字 -> 查/建 Historical_Collector -> 写入 Collection_Record
    """
    if not collector_str: return
    
    # 替换中文逗号，按逗号分割
    names = collector_str.replace('，', ',').split(',')
    
    for name in names:
        name = name.strip()
        if not name: continue
        
        # A. 查人名是否存在
        cursor.execute("SELECT CollectorID FROM Historical_Collector WHERE Name = %s", (name,))
        res = cursor.fetchone()
        
        if res:
            c_id = res['CollectorID']
        else:
            # B. 新建人名
            cursor.execute("INSERT INTO Historical_Collector (Name) VALUES (%s)", (name,))
            c_id = cursor.lastrowid
            
        # C. 建立关联
        cursor.execute(
            "INSERT INTO Collection_Record (SpecimenID, CollectorID) VALUES (%s, %s)",
            (specimen_id, c_id)
        )

# ==========================================
# 3. 核心录入模块 (Specimen Entry)
# ==========================================

def insert_herbarium(data, user_id):
    """
    插入腊叶标本 (含图片路径)
    """
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        # 1. 插入主表 (注意 ImagePath)
        # 这里包含了你之前要求补全的 MedicinalName, SpecimenCount, Usage_Text 等字段
        # 确保你已经运行了 ALTER TABLE 语句增加这些列，否则会报错
        sql = """
            INSERT INTO Herbarium_Specimen 
            (SpecimenID, PlantID, CollectionDate, Location, Altitude, Habitat, 
             Identifier, IdentifyDate, EntryUserID, AuditStatus, ImagePath,
             MedicinalName, SpecimenCount, Usage_Text)
            VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, 'Pending', %s, %s, %s, %s)
        """
        cursor.execute(sql, (
            data['specimen_id'], 
            data['plant_id'], 
            data['date'], 
            data['location'], 
            data['altitude'], 
            data['habitat'], 
            data['identifier'], 
            data['identify_date'], 
            user_id,
            data['image_path'],      # 图片路径
            data.get('medicinal_name'), # 药材名
            data.get('count'),          # 份数
            data.get('usage')           # 用途
        ))
        
        # 2. 处理多对多：采集人
        process_collectors(data['specimen_id'], data.get('collectors'), cursor)
        
        conn.commit()
        return True
    except Exception as e:
        print(f"插入腊叶失败: {e}")
        conn.rollback()
        return False
    finally:
        cursor.close()
        conn.close()

def insert_material(data, user_id):
    """
    插入药材标本 (含图片路径)
    """
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        # SQL 增加了 ImagePath
        sql = """
            INSERT INTO Material_Specimen 
            (MaterialID, PlantID, MedicineName, Category, Efficacy, Source, 
             EntryUserID, AuditStatus, ImagePath)
            VALUES (%s, %s, %s, %s, %s, %s, %s, 'Pending', %s)
        """
        cursor.execute(sql, (
            data['material_id'], 
            data['plant_id'], 
            data['medicine_name'], 
            data['category'], 
            data['efficacy'], 
            data['source'], 
            user_id,
            data['image_path'] # 图片路径
        ))
        conn.commit()
        return True
    except Exception as e:
        print(f"插入药材失败: {e}")
        conn.rollback()
        return False
    finally:
        cursor.close()
        conn.close()

# ==========================================
# 4. 详情查询模块 (Detail Query)
# ==========================================

def get_herbarium_detail(specimen_id):
    """
    查询腊叶标本详情 (关联植物表)
    """
    conn = get_db_connection()
    if not conn: return None
    cursor = conn.cursor(dictionary=True)
    try:
        # 使用 JOIN 连表查询，一次把标本信息和植物信息都查出来
        sql = """
            SELECT h.*, p.ChineseName, p.LatinName, p.Family, p.Genus, u.RealName as EntryUser
            FROM Herbarium_Specimen h
            JOIN Plant_Species p ON h.PlantID = p.PlantID
            LEFT JOIN Sys_User u ON h.EntryUserID = u.UserID
            WHERE h.SpecimenID = %s
        """
        cursor.execute(sql, (specimen_id,))
        result = cursor.fetchone()
        
        # 还要单独查一下采集人 (因为是多对多关系)
        if result:
            cursor.execute("""
                SELECT h.Name FROM Historical_Collector h
                JOIN Collection_Record c ON h.CollectorID = c.CollectorID
                WHERE c.SpecimenID = %s
            """, (specimen_id,))
            collectors = cursor.fetchall()
            # 把 [{'Name': '冯景秋'}, {'Name': '李媚'}] 变成 "冯景秋, 李媚"
            result['Collectors'] = ", ".join([c['Name'] for c in collectors])
            
        return result
    finally:
        cursor.close()
        conn.close()

def get_material_detail(material_id):
    """
    查询药材标本详情
    """
    conn = get_db_connection()
    if not conn: return None
    cursor = conn.cursor(dictionary=True)
    try:
        sql = """
            SELECT m.*, p.ChineseName as PlantName, p.LatinName, p.Family, u.RealName as EntryUser
            FROM Material_Specimen m
            JOIN Plant_Species p ON m.PlantID = p.PlantID
            LEFT JOIN Sys_User u ON m.EntryUserID = u.UserID
            WHERE m.MaterialID = %s
        """
        cursor.execute(sql, (material_id,))
        return cursor.fetchone()
    finally:
        cursor.close()
        conn.close()

# ==========================================
# 5. 列表查询模块 (List Query)
# ==========================================

# --- [新增] 获取筛选选项 (填充下拉框用) ---
def get_filter_options():
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        # 查所有科名 (去重)
        cursor.execute("SELECT DISTINCT Family FROM Plant_Species WHERE Family IS NOT NULL AND Family != ''")
        families = [r['Family'] for r in cursor.fetchall()]
        
        # 查所有采集地 (去重，只取前两个字作为省份/地区简化筛选，或者取完整字段)
        # 这里简单起见，直接取完整字段
        cursor.execute("SELECT DISTINCT Location FROM Herbarium_Specimen WHERE Location IS NOT NULL AND Location != ''")
        locations = [r['Location'] for r in cursor.fetchall()]
        
        return {'families': families, 'locations': locations}
    finally:
        cursor.close()
        conn.close()

# --- [修改] 升级版列表查询 (支持筛选) ---
def get_all_herbarium(family=None, location=None):
    conn = get_db_connection()
    if not conn: return []
    cursor = conn.cursor(dictionary=True)
    try:
        # 基础 SQL
        sql = """
            SELECT h.SpecimenID, h.ImagePath, p.ChineseName, p.LatinName 
            FROM Herbarium_Specimen h
            JOIN Plant_Species p ON h.PlantID = p.PlantID
            WHERE h.AuditStatus = 'Approved'
        """
        params = []
        
        # 动态增加筛选条件
        if family and family != 'all':
            sql += " AND p.Family = %s"
            params.append(family)
            
        if location and location != 'all':
            # 模糊查询地点
            sql += " AND h.Location LIKE %s"
            params.append(f"%{location}%")
            
        sql += " ORDER BY h.SpecimenID DESC LIMIT 50"
        
        cursor.execute(sql, tuple(params))
        return cursor.fetchall()
    finally:
        cursor.close()
        conn.close()

def get_all_materials():
    conn = get_db_connection()
    if not conn: return []
    cursor = conn.cursor(dictionary=True)
    try:
        sql = """
            SELECT m.MaterialID, m.ImagePath, m.MedicineName, p.LatinName, m.Category
            FROM Material_Specimen m
            JOIN Plant_Species p ON m.PlantID = p.PlantID
            WHERE m.AuditStatus = 'Approved'  -- <--- 核心修改
            ORDER BY m.MaterialID DESC LIMIT 50
        """
        cursor.execute(sql)
        return cursor.fetchall()
    finally:
        cursor.close()
        conn.close()

# ==========================================
# 6. 教师审核模块 (Audit System)
# ==========================================

def get_pending_items():
    """查询所有待审核的记录 (腊叶 + 药材)"""
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        items = []
        
        # 1. 查腊叶待审
        sql_h = """
            SELECT h.SpecimenID as ID, p.ChineseName as Name, 'herbarium' as Type, 
                   u.RealName as Submitter, h.CollectionDate as Date
            FROM Herbarium_Specimen h
            JOIN Plant_Species p ON h.PlantID = p.PlantID
            LEFT JOIN Sys_User u ON h.EntryUserID = u.UserID
            WHERE h.AuditStatus = 'Pending'
        """
        cursor.execute(sql_h)
        items.extend(cursor.fetchall())
        
        # 2. 查药材待审
        sql_m = """
            SELECT m.MaterialID as ID, m.MedicineName as Name, 'material' as Type,
                   u.RealName as Submitter, 'N/A' as Date
            FROM Material_Specimen m
            LEFT JOIN Sys_User u ON m.EntryUserID = u.UserID
            WHERE m.AuditStatus = 'Pending'
        """
        cursor.execute(sql_m)
        items.extend(cursor.fetchall())
        
        return items
    finally:
        cursor.close()
        conn.close()

def update_audit_status(type, id, status, teacher_id):
    """更新审核状态 (Approved / Rejected)"""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        table = "Herbarium_Specimen" if type == 'herbarium' else "Material_Specimen"
        id_col = "SpecimenID" if type == 'herbarium' else "MaterialID"
        
        # 记录是谁审的，什么时间审的
        sql = f"""
            UPDATE {table} 
            SET AuditStatus = %s, AuditUserID = %s, AuditTime = NOW() 
            WHERE {id_col} = %s
        """
        cursor.execute(sql, (status, teacher_id, id))
        conn.commit()
        return True
    except Exception as e:
        print(f"审核失败: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

# ==========================================
# 7. 搜索模块 (Search)
# ==========================================

def search_specimens(keyword):
    """
    全库搜索：同时查腊叶和药材
    匹配规则：名称 OR 学名 OR 功效 OR 科名 包含关键词
    """
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        results = []
        term = f"%{keyword}%" # 模糊查询通配符
        
        # 1. 搜腊叶 (只搜已通过的)
        sql_h = """
            SELECT h.SpecimenID as id, h.ImagePath, p.ChineseName as title, 
                   p.LatinName as subtitle, 'herbarium' as type, '腊叶标本' as type_label
            FROM Herbarium_Specimen h
            JOIN Plant_Species p ON h.PlantID = p.PlantID
            WHERE h.AuditStatus = 'Approved' 
            AND (p.ChineseName LIKE %s OR p.LatinName LIKE %s OR p.Family LIKE %s OR h.Usage_Text LIKE %s)
        """
        cursor.execute(sql_h, (term, term, term, term))
        results.extend(cursor.fetchall())
        
        # 2. 搜药材 (只搜已通过的)
        sql_m = """
            SELECT m.MaterialID as id, m.ImagePath, m.MedicineName as title, 
                   m.Efficacy as subtitle, 'material' as type, '药材标本' as type_label
            FROM Material_Specimen m
            WHERE m.AuditStatus = 'Approved'
            AND (m.MedicineName LIKE %s OR m.Efficacy LIKE %s)
        """
        cursor.execute(sql_m, (term, term))
        results.extend(cursor.fetchall())
        
        return results
    finally:
        cursor.close()
        conn.close()

# ==========================================
# 8. 删除模块 (Delete)
# ==========================================

def delete_specimen(type, id):
    """
    删除标本 (物理删除)
    """
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        if type == 'herbarium':
            # 先删关联表 (Collection_Record)，如果有外键约束的话
            cursor.execute("DELETE FROM Collection_Record WHERE SpecimenID = %s", (id,))
            # 再删主表
            cursor.execute("DELETE FROM Herbarium_Specimen WHERE SpecimenID = %s", (id,))
        elif type == 'material':
            cursor.execute("DELETE FROM Material_Specimen WHERE MaterialID = %s", (id,))
            
        conn.commit()
        return True
    except Exception as e:
        print(f"删除失败: {e}")
        conn.rollback()
        return False
    finally:
        cursor.close()
        conn.close()

# ==========================================
# 9. 统计看板模块 (Dashboard Stats)
# ==========================================

def get_dashboard_stats():
    """获取首页统计数据"""
    conn = get_db_connection()
    if not conn:
        return {'specimens': 0, 'species': 0, 'families': 0, 'collectors': 0}
        
    cursor = conn.cursor(dictionary=True)
    try:
        # 1. 统计已审核通过的标本总数 (腊叶 + 药材)
        cursor.execute("SELECT COUNT(*) as c FROM Herbarium_Specimen WHERE AuditStatus = 'Approved'")
        h_count = cursor.fetchone()['c']
        
        cursor.execute("SELECT COUNT(*) as c FROM Material_Specimen WHERE AuditStatus = 'Approved'")
        m_count = cursor.fetchone()['c']
        
        # 2. 统计收录物种数
        cursor.execute("SELECT COUNT(*) as c FROM Plant_Species")
        p_count = cursor.fetchone()['c']
        
        # 3. 统计涉及科数 (去重)
        cursor.execute("SELECT COUNT(DISTINCT Family) as c FROM Plant_Species")
        f_count = cursor.fetchone()['c']
        
        # 4. 统计采集人总数
        cursor.execute("SELECT COUNT(*) as c FROM Historical_Collector")
        c_count = cursor.fetchone()['c']
        
        return {
            'specimens': h_count + m_count,
            'species': p_count,
            'families': f_count,
            'collectors': c_count
        }
    except Exception as e:
        print(f"统计查询失败: {e}")
        return {'specimens': 0, 'species': 0, 'families': 0, 'collectors': 0}
    finally:
        cursor.close()
        conn.close()

# --- [新增] 查询某个用户的提交记录 ---
def get_user_submissions(user_id):
    conn = get_db_connection()
    cursor = conn.cursor(dictionary=True)
    try:
        # 查腊叶
        sql_h = """
            SELECT h.SpecimenID as ID, p.ChineseName as Name, 'herbarium' as Type, 
                   h.AuditStatus, h.CollectionDate as Date
            FROM Herbarium_Specimen h
            JOIN Plant_Species p ON h.PlantID = p.PlantID
            WHERE h.EntryUserID = %s
            ORDER BY h.AuditTime DESC, h.CollectionDate DESC
        """
        cursor.execute(sql_h, (user_id,))
        items = cursor.fetchall()
        
        # 查药材
        sql_m = """
            SELECT m.MaterialID as ID, m.MedicineName as Name, 'material' as Type,
                   m.AuditStatus, 'N/A' as Date
            FROM Material_Specimen m
            WHERE m.EntryUserID = %s
            ORDER BY m.AuditTime DESC
        """
        cursor.execute(sql_m, (user_id,))
        items.extend(cursor.fetchall())
        
        return items
    finally:
        cursor.close()
        conn.close()

# ==========================================
# 10. 管理员模块 (Admin System)
# ==========================================

def get_all_users_for_admin():
    """查询所有用户列表"""
    conn = get_db_connection()
    if not conn: return []
    cursor = conn.cursor(dictionary=True)
    try:
        cursor.execute("SELECT UserID, Username, RealName, Role FROM Sys_User ORDER BY UserID DESC")
        return cursor.fetchall()
    finally:
        cursor.close()
        conn.close()

def delete_user(user_id):
    """删除用户"""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("DELETE FROM Sys_User WHERE UserID = %s", (user_id,))
        conn.commit()
        return True
    except Exception as e:
        print(f"删除用户失败: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

def reset_user_password(user_id, default_pass='123456'):
    """重置密码"""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        # 注意：这里直接存明文，实际项目建议存 Hash
        cursor.execute("UPDATE Sys_User SET Password = %s WHERE UserID = %s", (default_pass, user_id))
        conn.commit()
        return True
    except Exception as e:
        print(f"重置密码失败: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

# ==========================================
# 11. 编辑更新模块 (Update)
# ==========================================

def update_herbarium(id, data):
    """更新腊叶标本信息"""
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        # 如果用户没上传新图 (image_path is None)，则保持原图不变
        # 这里用动态 SQL 拼接比较方便
        sql = "UPDATE Herbarium_Specimen SET CollectionDate=%s, Location=%s, Altitude=%s, Habitat=%s, Identifier=%s, MedicinalName=%s, SpecimenCount=%s, Usage_Text=%s, AuditStatus='Pending'"
        params = [data['date'], data['location'], data['altitude'], data['habitat'], data['identifier'], data['medicinal_name'], data['count'], data['usage']]
        
        if data['image_path']:
            sql += ", ImagePath=%s"
            params.append(data['image_path'])
            
        sql += " WHERE SpecimenID=%s"
        params.append(id)
        
        cursor.execute(sql, tuple(params))
        conn.commit()
        return True
    except Exception as e:
        print(f"更新失败: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

# 药材更新逻辑同理
def update_material(id, data):
    conn = get_db_connection()
    cursor = conn.cursor()
    try:
        sql = "UPDATE Material_Specimen SET MedicineName=%s, Category=%s, Efficacy=%s, Source=%s, AuditStatus='Pending'"
        params = [data['medicine_name'], data['category'], data['efficacy'], data['source']]
        
        if data['image_path']:
            sql += ", ImagePath=%s"
            params.append(data['image_path'])
            
        sql += " WHERE MaterialID=%s"
        params.append(id)
        
        cursor.execute(sql, tuple(params))
        conn.commit()
        return True
    except Exception as e:
        print(f"更新药材失败: {e}")
        return False
    finally:
        cursor.close()
        conn.close()

