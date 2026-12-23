from datetime import timedelta
import json

import pymysql
pymysql.install_as_MySQLdb()  # ⚡ IMPORTANTE: llamar la función
import MySQLdb
from flask import Flask, flash, redirect, request, url_for
from flask_login import LoginManager, current_user, logout_user
from flask_mysqldb import MySQL  # Necesario para la extensión de Flask
from flask_wtf.csrf import CSRFProtect
from config import Config

# Inicializar extensiones
csrf = CSRFProtect()
mysql = MySQL()
login_manager = LoginManager()

RUTAS_AUDITADAS_GET = (
    "/sis_primer_nivel/",
    "/urgencias/",
    "/egresos/",
    "/reportes/",
    "/indicador/",
    "/grafica/",
    "/agenda/",
    "/admin/",
    "/admin/auditoria",
)


def create_app():
    app = Flask(__name__)
    app.config.from_object(Config)
    app.secret_key = Config.SECRET_KEY

    app.config['SESSION_PERMANENT'] = False  # La sesión no es permanente por defecto
    app.config['SESSION_COOKIE_HTTPONLY'] = True
    app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'

    # Tamaño máximo para cargas
    app.config['MAX_CONTENT_LENGTH'] = 250 * 1024 * 1024  # 250 MB

    # Inicializar extensiones
    mysql.init_app(app)
    login_manager.init_app(app)
    login_manager.session_protection = "basic"
    csrf.init_app(app)

    login_manager.login_view = 'main.login'

    # --------------------------------------
    # IMPORTAR Y REGISTRAR BLUEPRINTS
    # --------------------------------------
    # from app.routes.auth_routes import main as auth_bp
    from app.routes.admin_routes import admin as admin_bp
    from app.routes.egresos import egresos as egresos_bp
    from app.routes.reportes import reportes as reportes_bp
    from app.routes.urgencias import urgencias as urgencias_bp
    from app.routes.sis import sis as sis_bp
    from app.routes.sis_primer_nivel import sis_pn as sis_pn_bp
    from app.routes.indicador import indicador as indicador_bp
    from app.routes.grafica import grafica as grafica_bp
    from app.routes.main import main as main_bp
    from app.routes.agenda import agenda as agenda_bp
    from app.routes.bienvenida import bienvenida_bp as bienvenida_bd

    # Usuario anónimo
    from app.models import Anonymous
    login_manager.anonymous_user = Anonymous

    # Rutas principales
    # app.register_blueprint(auth_bp)  # login
    app.register_blueprint(admin_bp, url_prefix='/admin')
    # app.register_blueprint(usuarios_bp, url_prefix='/usuarios')

    # Módulos hospitalarios
    app.register_blueprint(bienvenida_bd)
    app.register_blueprint(egresos_bp)
    app.register_blueprint(reportes_bp)
    app.register_blueprint(urgencias_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(sis_bp)
    app.register_blueprint(sis_pn_bp)
    app.register_blueprint(indicador_bp)
    app.register_blueprint(grafica_bp)
    app.register_blueprint(agenda_bp)

    # --------------------------------------
    # MANEJO DE ERRORES
    # --------------------------------------
    @app.errorhandler(404)
    def page_not_found(e):
        return "Página no encontrada", 404

    @app.errorhandler(500)
    def internal_server_error(e):
        return "Error interno del servidor", 500

    # --------------------------------------
    # BLOQUEAR USUARIOS INACTIVOS CON SESIÓN ABIERTA
    # --------------------------------------
    @app.before_request
    def check_active_user():
        if request.endpoint in ('main.login', 'static') or (request.endpoint and request.endpoint.startswith('static')):
            return None
        if current_user.is_authenticated and not getattr(current_user, 'activo', True):
            logout_user()
            flash('Tu cuenta ha sido desactivada.', 'warning')
            return redirect(url_for('main.login'))

    # --------------------------------------
    # AUDITORÍA AUTOMÁTICA DE VISTAS Y FILTROS
    # --------------------------------------
    @app.after_request
    def auditar_movimientos_automaticos(response):
        if response.status_code >= 400:
            return response

        if not getattr(current_user, 'is_authenticated', False):
            return response

        ruta = request.path or ''
        metodo = request.method

        if (
            ruta.startswith('/static/')
            or ruta.startswith('/admin/api/auditoria')
            or ruta.endswith('/api/exportar-desagregado-csv')
        ):
            return response

        payload = request.get_json(silent=True) if metodo == 'POST' else None
        accion = None
        detalle = None

        if metodo == 'POST' and '/api/filtrar' in ruta:
            accion = 'FILTRAR_SIS'
            payload = payload or {}
            detalle = {
                'anios': payload.get('anios', []),
                'meses': payload.get('meses', []),
                'jurisdicciones': payload.get('jurisdicciones', []),
                'municipios': payload.get('municipios', []),
                'unidades_count': len(payload.get('unidades') or []),
                'modo_desglose': payload.get('modo_desglose'),
            }
        elif metodo == 'GET' and any(ruta.startswith(p) for p in RUTAS_AUDITADAS_GET):
            accion = 'VER_MODULO'
            detalle = {'status': response.status_code}

        if accion:
            try:
                from app.utils.auditoria import registrar_auditoria
                registrar_auditoria(accion, detalle=detalle)
            except Exception as e:
                app.logger.warning(f'Auditoría automática omitida ({accion}): {e}')

        return response

    # --------------------------------------
    # CARGA DE USUARIO (Flask-Login)
    # --------------------------------------
    @login_manager.user_loader
    def load_user(user_id):
        cursor = mysql.connection.cursor(MySQLdb.cursors.DictCursor)
        try:
            cursor.execute("SELECT * FROM user WHERE id = %s", (user_id,))
            user_data = cursor.fetchone()
            if not user_data:
                return None

            from app.models import User
            return User(
                id=user_data['id'],
                nombre=user_data['nombre'],
                primer_apellido=user_data['primer_apellido'],
                segundo_apellido=user_data['segundo_apellido'],
                email=user_data['email'],
                username=user_data['username'],
                password=user_data['password'],
                rol_id=user_data['rol_id'],
                activo=user_data.get('activo', 1),
                fecha_registro=user_data.get('fecha_registro'),
                nombre_oculto=user_data.get('nombre_oculto', '')
            )
        finally:
            cursor.close()

    return app


