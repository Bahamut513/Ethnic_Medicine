import os
import uuid
from flask import Flask, jsonify, render_template, request, redirect, url_for, flash
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.utils import secure_filename
from dotenv import load_dotenv
import db_utils
import qrcode
from io import BytesIO
import base64
import requests
import json
import re

# 百度OCR相关（需替换为自己的密钥）
from aip import AipOcr

# 1. 加载环境配置
load_dotenv()

app = Flask(__name__)
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY', 'default_insecure_key')

# 2. 百度AI OCR配置（请替换为自己的APP_ID、API_KEY、SECRET_KEY）
# 前往百度智能云申请：https://cloud.baidu.com/product/ocr
BAIDU_OCR_APP_ID = "121368205"  # 必须替换！
BAIDU_OCR_API_KEY = "KzupLC6KvQO1fdqapDV4xK3E"
BAIDU_OCR_SECRET_KEY = "GXkInztfycTAH6wAAQPfBvf7PIJqarAt"

# 修正：AipOcr初始化参数顺序（APP_ID, API_KEY, SECRET_KEY）
client = AipOcr(BAIDU_OCR_APP_ID, BAIDU_OCR_API_KEY, BAIDU_OCR_SECRET_KEY)

# 3. 配置图片上传
UPLOAD_FOLDER = 'static/uploads'
ALLOWED_EXTENSIONS = {'png', 'jpg', 'jpeg', 'gif'}
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

# 确保上传文件夹存在
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)

def allowed_file(filename):
    """检查文件后缀名是否合法"""
    return '.' in filename and \
           filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS

# 4. 配置 Flask-Login
login_manager = LoginManager()
login_manager.init_app(app)
login_manager.login_view = 'login'
login_manager.login_message = "请先登录后访问。"

# 定义 User 类 (适配 Flask-Login)
class User(UserMixin):
    def __init__(self, user_data):
        self.id = user_data['UserID']
        self.username = user_data['Username']
        self.real_name = user_data['RealName']
        self.role = user_data['Role']
        self.password = user_data['Password'] 

    @property
    def RealName(self):
        return self.real_name

@login_manager.user_loader
def load_user(user_id):
    user_data = db_utils.get_user_by_id(user_id)
    if user_data:
        return User(user_data)
    return None

# ==========================================
# 路由模块 (Routes)
# ==========================================

# --- 首页路由 (读取真实数据) ---
@app.route('/')
def index():
    # 1. 获取精选数据 (前6条)
    herb_list = db_utils.get_all_herbarium()[:3]
    mat_list = db_utils.get_all_materials()[:3]
    
    for h in herb_list: h['type'] = 'herbarium'
    for m in mat_list: m['type'] = 'material'
    
    featured_items = herb_list + mat_list
    
    # 2. 获取统计数据
    stats = db_utils.get_dashboard_stats()
    
    # 3. 传给模板
    return render_template('index.html', featured_items=featured_items, stats=stats)


# --- 删除标本 (权限逻辑升级) ---
@app.route('/delete/<type>/<id>')
@login_required
def delete_item(type, id):
    # 1. 获取标本详情，为了检查是谁录入的
    if type == 'herbarium':
        item = db_utils.get_herbarium_detail(id)
    else:
        item = db_utils.get_material_detail(id)
    
    if not item:
        flash('未找到该记录', 'error')
        return redirect(url_for('dashboard'))

    # 2. 权限检查
    # 允许删除的情况：
    # A. 我是老师或管理员 (随便删)
    # B. 我是学生，且这条数据是我录入的 (EntryUserID匹配)，且状态不是 Approved (已通过的不能删)
    
    is_admin_or_teacher = current_user.role in ['Teacher', 'Admin']
    is_my_data = str(item.get('EntryUserID')) == str(current_user.id)
    is_not_approved = item.get('AuditStatus') != 'Approved'

    if is_admin_or_teacher or (is_my_data and is_not_approved):
        # 执行删除
        if db_utils.delete_specimen(type, id):
            flash('删除成功', 'success')
        else:
            flash('删除失败，请重试', 'error')
    else:
        flash('权限不足：您不能删除此记录（已通过审核的数据无法删除）', 'error')

    # 删除后跳回哪里？
    # 如果是 Dashboard 来的，回 Dashboard；如果是列表页来的，回列表
    # 这里简单处理：直接回 Dashboard，或者根据 Referrer
    return redirect(request.referrer or url_for('dashboard'))

# --- 登录 ---
@app.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('index'))

    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        
        user_data = db_utils.get_user_by_username(username)
        
        if user_data and user_data['Password'] == password:
            user = User(user_data)
            login_user(user)
            flash('登录成功！', 'success')
            return redirect(url_for('index'))
        else:
            flash('账号或密码错误，请检查。', 'error')
    
    return render_template('login.html')

# --- 注册页面 (带邀请码逻辑) ---
@app.route('/register', methods=['GET', 'POST'])
def register():
    if current_user.is_authenticated:
        return redirect(url_for('index'))

    if request.method == 'POST':
        username = request.form.get('username')
        real_name = request.form.get('real_name')
        password = request.form.get('password')
        confirm = request.form.get('confirm_password')
        invite_code = request.form.get('invite_code', '').strip()

        if password != confirm:
            flash('两次输入的密码不一致！', 'error')
            return render_template('register.html')

        if db_utils.get_user_by_username(username):
            flash('该学号/工号已被注册！', 'error')
            return render_template('register.html')

        # 角色判定逻辑
        role = 'Student'
        
        if invite_code == 'TEA2025':
            role = 'Teacher'
        elif invite_code == 'ADM8888':
            role = 'Admin'
        elif invite_code != '':
            flash('邀请码错误！学生请留空。', 'error')
            return render_template('register.html')

        # 写入数据库
        if db_utils.add_user(username, password, real_name, role=role):
            if role == 'Teacher':
                flash(f'尊敬的教师，注册成功！请登录审核数据。', 'success')
            elif role == 'Admin':
                flash(f'管理员账号创建成功！', 'success')
            else:
                flash('注册成功！请登录。', 'success')
                
            return redirect(url_for('login'))
        else:
            flash('注册失败，请联系管理员。', 'error')

    return render_template('register.html')

# --- 退出 ---
@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('index'))

# --- 数据录入页面 ---
@app.route('/entry')
@login_required
def entry_page():
    return render_template('entry.html')

# --- 提交腊叶标本 ---
@app.route('/entry/herbarium', methods=['POST'])
@login_required
def entry_herbarium():
    # 1. 处理图片上传
    image_path = None
    if 'specimen_image' in request.files:
        file = request.files['specimen_image']
        if file and allowed_file(file.filename):
            ext = file.filename.rsplit('.', 1)[1].lower()
            filename = f"herb_{uuid.uuid4().hex}.{ext}"
            file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
            image_path = f"uploads/{filename}"

    # 2. 处理植物关联
    plant_id = db_utils.get_or_create_plant(
        request.form.get('chinese_name'),
        request.form.get('latin_name'),
        request.form.get('family')
    )
    
    if not plant_id:
        flash('系统未收录该植物！请填写完整的“拉丁学名”和“科名”以创建新条目。', 'error')
        return redirect('/entry')

    # 3. 准备数据
    data = {
        'specimen_id': request.form.get('specimen_id'),
        'plant_id': plant_id,
        'collectors': request.form.get('collectors'),
        'date': request.form.get('date'),
        'location': request.form.get('location'),
        'altitude': request.form.get('altitude') or 0,
        'habitat': request.form.get('habitat'),
        'identifier': request.form.get('identifier'),
        'identify_date': request.form.get('identify_date'),
        'image_path': image_path,
        'medicinal_name': request.form.get('medicinal_name'),
        'count': request.form.get('count') or 1,
        'usage': request.form.get('usage')
    }

    # 4. 写入数据库
    if db_utils.insert_herbarium(data, current_user.id):
        flash('腊叶标本录入成功！等待审核。', 'success')
    else:
        flash('录入失败，请检查采集号是否重复。', 'error')
    
    return redirect('/entry')

# --- 提交药材标本 ---
@app.route('/entry/material', methods=['POST'])
@login_required
def entry_material():
    # 1. 处理图片
    image_path = None
    if 'material_image' in request.files:
        file = request.files['material_image']
        if file and allowed_file(file.filename):
            ext = file.filename.rsplit('.', 1)[1].lower()
            filename = f"mat_{uuid.uuid4().hex}.{ext}"
            file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
            image_path = f"uploads/{filename}"

    # 2. 处理植物关联
    plant_id = db_utils.get_or_create_plant(
        request.form.get('plant_chinese_name'),
        request.form.get('plant_latin_name'),
        request.form.get('plant_family')
    )
    
    if not plant_id:
        flash('请补充完整的植物拉丁名和科名。', 'error')
        return redirect('/entry')

    # 3. 准备数据
    data = {
        'material_id': request.form.get('material_id'),
        'plant_id': plant_id,
        'medicine_name': request.form.get('medicine_name'),
        'category': request.form.get('category'),
        'efficacy': request.form.get('efficacy'),
        'source': request.form.get('source'),
        'image_path': image_path
    }

    if db_utils.insert_material(data, current_user.id):
        flash('药材标本录入成功！等待审核。', 'success')
    else:
        flash('录入失败，药材编号可能重复。', 'error')

    return redirect('/entry')

# --- 标本库列表页 ---
@app.route('/collections')
def collections():
    # 1. 获取 URL 参数
    family_filter = request.args.get('family', 'all')
    location_filter = request.args.get('location', 'all')
    
    # 2. 获取筛选选项
    options = db_utils.get_filter_options()
    
    # 3. 查数据
    herbarium_list = db_utils.get_all_herbarium(family_filter, location_filter)
    material_list = db_utils.get_all_materials()
    
    return render_template('collections.html', 
                           herbarium_list=herbarium_list, 
                           material_list=material_list,
                           options=options,
                           curr_fam=family_filter,
                           curr_loc=location_filter)

# --- 二维码生成工具函数 ---
def generate_qrcode_base64(data):
    """生成二维码并转为base64字符串"""
    qr = qrcode.QRCode(version=1, box_size=10, border=4)
    qr.add_data(data)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    
    buffered = BytesIO()
    img.save(buffered, format="PNG")
    img_str = base64.b64encode(buffered.getvalue()).decode()
    return f"data:image/png;base64,{img_str}"

# --- 详情页路由 ---
@app.route('/detail/<type>/<id>')
def detail(type, id):
    item = None
    if type == 'herbarium':
        item = db_utils.get_herbarium_detail(id)
        if item:
            item['type_label'] = '腊叶标本'
            item['name'] = item['ChineseName']
            item['id'] = item['SpecimenID']
    elif type == 'material':
        item = db_utils.get_material_detail(id)
        if item:
            item['type_label'] = '药材标本'
            item['name'] = item['MedicineName']
            item['id'] = item['MaterialID']
    
    if not item:
        return "未找到该标本信息", 404

    # 生成本页面的完整 URL
    qr_code = generate_qrcode_base64(request.url)

    return render_template('detail.html', item=item, qr_code=qr_code)

# --- 教师审核大厅 ---
@app.route('/audit')
@login_required
def audit_page():
    # 权限检查
    if current_user.role not in ['Teacher', 'Admin']:
        flash('权限不足：只有教师可以访问审核页面。', 'error')
        return redirect(url_for('index'))
        
    pending_list = db_utils.get_pending_items()
    return render_template('audit.html', items=pending_list)

# --- 执行审核操作 ---
@app.route('/audit/<action>/<type>/<id>')
@login_required
def audit_action(action, type, id):
    if current_user.role not in ['Teacher', 'Admin']:
        return jsonify({"status": "error", "msg": "权限不足"})
    
    # action 只能是 approve 或 reject
    status = 'Approved' if action == 'approve' else 'Rejected'
    
    if db_utils.update_audit_status(type, id, status, current_user.id):
        flash(f'操作成功：已{status}该条目。', 'success')
    else:
        flash('操作失败，请重试。', 'error')
        
    return redirect(url_for('audit_page'))

# --- 编辑页面 ---
@app.route('/edit/<type>/<id>', methods=['GET', 'POST'])
@login_required
def edit_item(type, id):
    # 权限检查
    if current_user.role not in ['Teacher', 'Admin']:
        flash('权限不足：只有教师或管理员可以编辑数据。', 'error')
        return redirect(url_for('detail', type=type, id=id))
    
    if request.method == 'GET':
        # 查出旧数据
        if type == 'herbarium':
            item = db_utils.get_herbarium_detail(id)
        else:
            item = db_utils.get_material_detail(id)
            
        if not item: return "数据不存在", 404
        return render_template('edit.html', type=type, item=item)

    # 保存修改
    image_path = None
    file_key = 'specimen_image' if type == 'herbarium' else 'material_image'
    if file_key in request.files:
        file = request.files[file_key]
        if file and allowed_file(file.filename):
            filename = f"update_{uuid.uuid4().hex}.jpg"
            file.save(os.path.join(app.config['UPLOAD_FOLDER'], filename))
            image_path = f"uploads/{filename}"

    if type == 'herbarium':
        data = {
            'date': request.form.get('date'),
            'location': request.form.get('location'),
            'altitude': request.form.get('altitude') or 0,
            'habitat': request.form.get('habitat'),
            'identifier': request.form.get('identifier'),
            'medicinal_name': request.form.get('medicinal_name'),
            'count': request.form.get('count'),
            'usage': request.form.get('usage'),
            'image_path': image_path
        }
        db_utils.update_herbarium(id, data)
    else:
        data = {
            'medicine_name': request.form.get('medicine_name'),
            'category': request.form.get('category'),
            'efficacy': request.form.get('efficacy'),
            'source': request.form.get('source'),
            'image_path': image_path
        }
        db_utils.update_material(id, data)
        
    flash('修改成功！数据已更新并重置为待审核状态。', 'success')
    return redirect(url_for('detail', type=type, id=id))

# --- 搜索功能 ---
@app.route('/search')
def search():
    keyword = request.args.get('q', '').strip()
    
    if not keyword:
        return redirect(url_for('index'))
        
    results = db_utils.search_specimens(keyword)
    
    return render_template('search_result.html', keyword=keyword, results=results)

# --- 获取用户列表API ---
@app.route('/api/users')
def get_users():
    users = db_utils.query_all_users()
    return jsonify({"data": users})

# --- 个人中心 ---
@app.route('/dashboard')
@login_required
def dashboard():
    my_items = db_utils.get_user_submissions(current_user.id)
    return render_template('dashboard.html', items=my_items)

# --- 管理员：用户列表 ---
@app.route('/admin/users')
@login_required
def admin_users():
    # 权限拦截
    if current_user.role != 'Admin':
        flash('权限不足：非管理员禁止访问。', 'error')
        return redirect(url_for('index'))
    
    users = db_utils.get_all_users_for_admin()
    return render_template('admin_users.html', users=users)

# --- 管理员：删除用户 ---
@app.route('/admin/delete_user/<int:id>')
@login_required
def admin_delete_user(id):
    if current_user.role != 'Admin': return redirect('/')
    
    # 防止删自己
    if id == current_user.id:
        flash('不能删除自己！', 'error')
    elif db_utils.delete_user(id):
        flash('用户已删除。', 'success')
    else:
        flash('删除失败。', 'error')
        
    return redirect('/admin/users')

# --- 管理员：重置密码 ---
@app.route('/admin/reset_pwd/<int:id>')
@login_required
def admin_reset_pwd(id):
    if current_user.role != 'Admin': return redirect('/')
    
    if db_utils.reset_user_password(id):
        flash('密码已重置为 123456', 'success')
    else:
        flash('重置失败。', 'error')
        
    return redirect('/admin/users')

@app.route('/ocr/recognize', methods=['POST'])
@login_required
def ocr_recognize():
    """
    处理OCR识别请求：修复采集日期格式，适配date输入框
    """
    try:
        # 1. 接收上传的图片文件和类型参数
        if 'image' not in request.files:
            return jsonify({'success': False, 'message': '未上传图片文件'})
        
        file = request.files['image']
        specimen_type = request.form.get('type', 'material')
        if file.filename == '':
            return jsonify({'success': False, 'message': '图片文件名为空'})
        
        # 2. 读取图片二进制数据
        image_data = file.read()
        
        # 检查图片是否为空
        if len(image_data) == 0:
            return jsonify({'success': False, 'message': '上传的图片为空文件'})
        
        # 检查图片大小（百度OCR高精度接口限制4MB）
        if len(image_data) > 4 * 1024 * 1024:
            return jsonify({'success': False, 'message': '图片大小超过4MB，请压缩后上传'})
        
        # 3. 调用百度OCR（先高精度，失败则通用）
        try:
            res = client.basicAccurate(image_data)
            if 'words_result' not in res or len(res['words_result']) == 0:
                res = client.basicGeneral(image_data)
        except Exception as e:
            app.logger.error(f'百度OCR调用失败：{str(e)}')
            return jsonify({'success': False, 'message': 'OCR接口调用失败，请检查密钥配置'})
        
        # 4. 检查识别结果
        if 'words_result' not in res or len(res['words_result']) == 0:
            return jsonify({'success': False, 'message': 'OCR识别无结果，请更换清晰的图片'})
        
        # 5. 拼接OCR识别的文本并进行预处理
        ocr_text = ' '.join([item['words'] for item in res['words_result']])
        ocr_text = ocr_text.replace('　', ' ') \
                           .replace('  ', ' ') \
                           .replace('：', ':') \
                           .replace('来 源', '来源') \
                           .replace('来  源', '来源')
        app.logger.info(f'OCR识别原始文本：{ocr_text}')
        
        # 6. 解析文本：按标本类型分别提取字段
        base_data = {}
        
        if specimen_type == 'herbarium':
            # ---------------------- 腊叶标本：全量字段精准提取 ----------------------
            # 核心字段
            specimen_id_match = re.search(r'采集号[:：]\s*([^标本份采集人]+?)\s*(标本份|采集人|$)', ocr_text)
            base_data['code'] = specimen_id_match.group(1).strip() if specimen_id_match else ''
            
            # 标本份数
            count_match = re.search(r'标本份数[:：]\s*([^采集人日期]+?)\s*(采集人|采集日期|$)', ocr_text)
            base_data['count'] = count_match.group(1).strip() if count_match else ''
            
            # 采集人
            collectors_match = re.search(r'采集人[:：]\s*([^采集日期地点]+?)\s*(采集日期|采集地点|$)', ocr_text)
            base_data['collectors'] = collectors_match.group(1).strip() if collectors_match else ''
            
            # 采集日期
            date_match = re.search(r'采集日期[:：]\s*([^采集地点生境]+?)\s*(采集地点|生境|$)', ocr_text)
            raw_date = date_match.group(1).strip() if date_match else ''
            # 日期格式转换：将2025/12/21转为2025-12-21，适配date输入框
            if raw_date:
                # 处理斜杠、横杠、点等分隔符
                formatted_date = raw_date.replace('/', '-').replace('.', '-').replace('\\', '-')
                base_data['date'] = formatted_date
            else:
                base_data['date'] = ''
            
            # 采集地点
            location_match = re.search(r'采集地点[:：]\s*([^生境海拔]+?)\s*(生境|海拔|$)', ocr_text)
            base_data['location'] = location_match.group(1).strip() if location_match else ''
            
            # 生境
            habitat_match = re.search(r'生境[:：]\s*([^海拔科名]+?)\s*(海拔|科名|$)', ocr_text)
            base_data['habitat'] = habitat_match.group(1).strip() if habitat_match else ''
            
            # 海拔（提取数字，去除单位）
            altitude_match = re.search(r'海拔[:：]\s*(\d+)\s*米?\s*(科名|中文名|$)', ocr_text)
            base_data['altitude'] = altitude_match.group(1).strip() if altitude_match else ''
            
            # 科名
            family_match = re.search(r'科名[:：]\s*([^中文名学名]+?)\s*(中文名|学名|$)', ocr_text)
            base_data['family'] = family_match.group(1).strip() if family_match else ''
            
            # 中文名
            chinese_name_match = re.search(r'中文名[:：]\s*([^学名药材名]+?)\s*(学名|药材名|$)', ocr_text)
            base_data['plant_name'] = chinese_name_match.group(1).strip() if chinese_name_match else ''
            
            # 学名（拉丁名）
            latin_name_match = re.search(r'学名[:：]\s*([^药材名药用部位]+?)\s*(药材名|药用部位|$)', ocr_text)
            base_data['latin_name'] = latin_name_match.group(1).strip() if latin_name_match else ''
            
            # 药材名（别名）
            medicine_name_match = re.search(r'药材名[:：]\s*([^药用部位用途]+?)\s*(药用部位|用途|$)', ocr_text)
            base_data['medicine_name'] = medicine_name_match.group(1).strip() if medicine_name_match else ''
            
            # 药用部位
            part_match = re.search(r'药用部位[:：]\s*([^用途]+?)\s*(用途|$)', ocr_text)
            base_data['part'] = part_match.group(1).strip() if part_match else ''
            
            # 用途
            usage_match = re.search(r'用途[:：]\s*([^$]+?)\s*$', ocr_text)
            base_data['efficacy'] = usage_match.group(1).strip() if usage_match else ''
        
        else:
            # ---------------------- 药材标本：原有逻辑保留 ----------------------
            plant_name_match = re.search(r'植物名\s*([^拉丁名科属功]+?)\s*(拉丁名|科属|功|$)', ocr_text)
            base_data['plant_name'] = plant_name_match.group(1).replace(' ', '').strip() if plant_name_match else ''
            
            herb_name_match = re.search(r'药材名\s*([^植物名拉丁名科属功]+?)\s*(植物名|拉丁名|科属|功|$)', ocr_text)
            base_data['medicine_name'] = herb_name_match.group(1).replace(' ', '').strip() if herb_name_match else ''
            
            latin_match = re.search(r'拉丁名\s*([^科属功]+?)\s*(科属|功|$)', ocr_text)
            base_data['latin_name'] = latin_match.group(1).strip() if latin_match else ''
            
            family_genus_match = re.search(r'科属\s*([^功效源]+?)\s*(功效|源|$)', ocr_text)
            base_data['family'] = family_genus_match.group(1).strip() if family_genus_match else ''
            
            efficacy_match = re.search(r'功效\s*([^来源]+?)\s*(来源|$)', ocr_text)
            base_data['efficacy'] = efficacy_match.group(1).strip() if efficacy_match else ''
            
            source_match = re.search(r'来源\s*(.*?)\s*$', ocr_text)
            base_data['source'] = source_match.group(1).strip() if source_match else ''
            
            code_match = re.search(r'编号\s*([^源功效]+?)\s*(源|功效|$)', ocr_text)
            base_data['code'] = code_match.group(1).strip() if code_match else ''
        
        # 7. 根据标本类型映射为对应表单字段（全量映射）
        data = {}
        if specimen_type == 'herbarium':
            # 腊叶标本：全量字段映射（与表单name一一对应）
            data['chinese_name'] = base_data['plant_name']        # 中文名
            data['latin_name'] = base_data['latin_name']          # 学名（拉丁名）
            data['family'] = base_data['family']                  # 科名
            data['specimen_id'] = base_data['code']               # 采集号
            data['count'] = base_data['count']                    # 标本份数
            data['collectors'] = base_data['collectors']          # 采集人
            data['date'] = base_data['date']                      # 采集日期（已格式化）
            data['location'] = base_data['location']              # 采集地点
            data['habitat'] = base_data['habitat']                # 生境
            data['altitude'] = base_data['altitude']              # 海拔
            data['medicinal_name'] = base_data['medicine_name']   # 药材名（别名）
            data['part'] = base_data['part']                      # 药用部位
            data['usage'] = base_data['efficacy']                 # 功能用途
        
        else:
            # 药材标本字段映射
            data['plant_chinese_name'] = base_data['plant_name']
            data['plant_latin_name'] = base_data['latin_name']
            data['plant_family'] = base_data['family']
            data['medicine_name'] = base_data['medicine_name']
            data['efficacy'] = base_data['efficacy']
            data['source'] = base_data['source']
            data['material_id'] = base_data['code']
            data['category'] = '根及根茎类'.strip()
        
        app.logger.info(f'提取的字段数据（{specimen_type}）：{data}')
        
        # 8. 返回识别结果
        return jsonify({'success': True, 'data': data, 'type': specimen_type})
    
    except Exception as e:
        app.logger.error(f'OCR识别异常：{str(e)}')
        return jsonify({'success': False, 'message': f'服务器内部错误：{str(e)}'})
    

if __name__ == '__main__':
    app.run(debug=True, port=5000,host='0.0.0.0')