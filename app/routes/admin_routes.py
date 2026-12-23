import json
import numpy as np
import pandas as pd
import zipfile
import os
import shutil
import threading
import MySQLdb
from flask import Blueprint, render_template, request, redirect, url_for, flash, current_app, session, jsonify
from flask_login import login_required, current_user
from app import mysql
from werkzeug.security import generate_password_hash
from werkzeug.utils import secure_filename
from functools import wraps


admin = Blueprint('admin', __name__)


ROLES = [
    {'id': 1, 'nombre': 'Usuario'},
    {'id': 6, 'nombre': 'Administrador'}
]

ROLES_MAP = {r['id']: r['nombre'] for r in ROLES}
ROL_ADMIN_ID = 6


def obtener_nombre_rol(rol_id):
    return ROLES_MAP.get(rol_id, f"Rol {rol_id}" if rol_id is not None else "Sin rol")


def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated:
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"status": "error", "message": "No autenticado"}), 401
            return redirect(url_for("auth.login", next=request.url))

        rol_actual = getattr(current_user, "rol_id", None)
        if rol_actual != ROL_ADMIN_ID:
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"status": "error", "message": "No tienes permisos de administrador"}), 403
            flash("No tienes permisos para acceder a esta página.", "danger")
            return redirect(url_for("main.dashboard"))

        return f(*args, **kwargs)
    return decorated_function


@admin.route('/')
@login_required
@admin_required
def dashboard():
    return render_template('admin/dashboard.html')


@admin.route("/auditoria")
@login_required
@admin_required
def vista_auditoria():
    return render_template("admin/auditoria.html")


def _get_field(name, default=''):
    val = request.form.get(name, default)
    return val.strip() if isinstance(val, str) else default


@admin.route("/api/auditoria")
@login_required
@admin_required
def api_auditoria():
    usuario = (request.args.get("usuario") or "").strip()
    accion = (request.args.get("accion") or "").strip()
    fecha_desde = (request.args.get("desde") or "").strip()
    fecha_hasta = (request.args.get("hasta") or "").strip()

    try:
        limite = min(max(int(request.args.get("limit", 100)), 1), 500)
    except (TypeError, ValueError):
        limite = 100

    where = ["1=1"]
    params = []

    if usuario:
        where.append("username LIKE %s")
        params.append(f"%{usuario}%")
    if accion:
        where.append("accion = %s")
        params.append(accion)
    if fecha_desde:
        where.append("creado_en >= %s")
        params.append(f"{fecha_desde} 00:00:00")
    if fecha_hasta:
        where.append("creado_en <= %s")
        params.append(f"{fecha_hasta} 23:59:59")

    sql = f"""
        SELECT id, user_id, username, rol, accion, ruta, metodo, detalle, ip_address, creado_en
        FROM audit_logs
        WHERE {' AND '.join(where)}
        ORDER BY creado_en DESC, id DESC
        LIMIT %s
    """
    params.append(limite)

    cursor = mysql.connection.cursor(MySQLdb.cursors.DictCursor)
    try:
        cursor.execute(sql, params)
        filas = cursor.fetchall() or []
        for f in filas:
            if f.get("creado_en"):
                f["creado_en"] = str(f["creado_en"])
            if isinstance(f.get("detalle"), (bytes, bytearray, str)):
                try:
                    f["detalle"] = json.loads(f["detalle"])
                except Exception:
                    pass
        return jsonify({"status": "success", "data": filas})
    finally:
        cursor.close()


# ------------------------------
# CREAR Y LISTAR USUARIOS
# ------------------------------
@admin.route('/usuarios/crear', methods=['GET', 'POST'])
@login_required
@admin_required
def crear_usuario():
    if request.method == 'POST':
        nombre = _get_field('nombre')
        primer_apellido = _get_field('primer_apellido')
        segundo_apellido = _get_field('segundo_apellido')
        email = _get_field('email').lower()
        username = _get_field('username')
        password = _get_field('password')
        rol_id = _get_field('rol_id')
        activo = 1 if request.form.get('activo') else 0

        if not (nombre and primer_apellido and email and username and password and rol_id):
            flash('Por favor, completa todos los campos obligatorios.', 'danger')
            return redirect(url_for('admin.crear_usuario'))

        cursor = mysql.connection.cursor(MySQLdb.cursors.DictCursor)
        try:
            cursor.execute(
                "SELECT id, username, email FROM user WHERE username = %s OR email = %s",
                (username, email)
            )
            existente = cursor.fetchone()
            if existente:
                if existente['username'] == username:
                    flash('El nombre de usuario ya está en uso.', 'danger')
                else:
                    flash('El correo electrónico ya está registrado.', 'danger')
                return redirect(url_for('admin.crear_usuario'))

            hashed_password = generate_password_hash(
                password, method='pbkdf2:sha256', salt_length=16
            )

            cursor.execute("""
                INSERT INTO user
                    (nombre, primer_apellido, segundo_apellido, email, username, password, rol_id, nombre_oculto, activo)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
            """, (
                nombre,
                primer_apellido,
                segundo_apellido or '',
                email,
                username,
                hashed_password,
                int(rol_id),
                '',
                activo
            ))
            mysql.connection.commit()
            flash('Usuario registrado exitosamente.', 'success')
        except Exception as e:
            mysql.connection.rollback()
            current_app.logger.error(f'Error al registrar usuario: {e}')
            flash('Error al registrar usuario.', 'danger')
        finally:
            cursor.close()

        return redirect(url_for('admin.crear_usuario'))

    # GET: listar usuarios
    cursor = mysql.connection.cursor(MySQLdb.cursors.DictCursor)
    try:
        cursor.execute("SELECT * FROM user ORDER BY id DESC")
        usuarios = cursor.fetchall()
    except Exception as e:
        current_app.logger.error(f'Error al obtener lista de usuarios: {e}')
        usuarios = []
    finally:
        cursor.close()

    return render_template('admin/crear_usuario.html', usuarios=usuarios, roles=ROLES)


# ------------------------------
# EDITAR USUARIO
# ------------------------------
@admin.route('/usuarios/editar/<int:id>', methods=['GET', 'POST'])
@login_required
@admin_required
def editar_usuario(id):
    cursor = mysql.connection.cursor(MySQLdb.cursors.DictCursor)
    try:
        cursor.execute("SELECT * FROM user WHERE id = %s", (id,))
        usuario = cursor.fetchone()
        if not usuario:
            flash('El usuario no existe.', 'warning')
            return redirect(url_for('admin.crear_usuario'))

        if request.method == 'POST':
            nombre = _get_field('nombre')
            primer_apellido = _get_field('primer_apellido')
            segundo_apellido = _get_field('segundo_apellido')
            email = _get_field('email').lower()
            username = _get_field('username')
            password = _get_field('password')  # Opcional al editar
            rol_id = _get_field('rol_id')
            activo = 1 if request.form.get('activo') else 0

            if not (nombre and primer_apellido and email and username and rol_id):
                flash('Por favor, completa todos los campos obligatorios.', 'danger')
                return redirect(url_for('admin.editar_usuario', id=id))

            if id == current_user.id and activo == 0:
                flash('No puedes desactivar tu propio usuario.', 'warning')
                return redirect(url_for('admin.editar_usuario', id=id))

            cursor.execute(
                "SELECT id, username, email FROM user WHERE (username = %s OR email = %s) AND id != %s",
                (username, email, id)
            )
            duplicado = cursor.fetchone()
            if duplicado:
                if duplicado['username'] == username:
                    flash('Ese nombre de usuario ya pertenece a otro usuario.', 'danger')
                else:
                    flash('Ese correo electrónico ya pertenece a otro usuario.', 'danger')
                return redirect(url_for('admin.editar_usuario', id=id))

            if password:
                hashed_password = generate_password_hash(
                    password, method='pbkdf2:sha256', salt_length=16
                )
                cursor.execute("""
                    UPDATE user
                    SET nombre = %s,
                        primer_apellido = %s,
                        segundo_apellido = %s,
                        email = %s,
                        username = %s,
                        password = %s,
                        rol_id = %s,
                        activo = %s
                    WHERE id = %s
                """, (
                    nombre, primer_apellido, segundo_apellido,
                    email, username, hashed_password, int(rol_id), activo, id
                ))
            else:
                cursor.execute("""
                    UPDATE user
                    SET nombre = %s,
                        primer_apellido = %s,
                        segundo_apellido = %s,
                        email = %s,
                        username = %s,
                        rol_id = %s,
                        activo = %s
                    WHERE id = %s
                """, (
                    nombre, primer_apellido, segundo_apellido,
                    email, username, int(rol_id), activo, id
                ))

            mysql.connection.commit()
            flash('Usuario actualizado exitosamente.', 'success')
            return redirect(url_for('admin.crear_usuario'))

        return render_template('admin/editar_usuario.html', usuario=usuario, roles=ROLES)

    except Exception as e:
        mysql.connection.rollback()
        current_app.logger.error(f'Error al editar usuario {id}: {e}')
        flash('Error al actualizar el usuario.', 'danger')
        return redirect(url_for('admin.crear_usuario'))
    finally:
        cursor.close()


# ------------------------------
# ACTIVAR / DESACTIVAR (CHECKLIST / TOGGLE)
# ------------------------------
@admin.route('/usuarios/toggle_activo/<int:id>', methods=['POST'])
@login_required
@admin_required
def toggle_activo_usuario(id):
    if id == current_user.id:
        flash('No puedes desactivar tu propia cuenta.', 'warning')
        return redirect(url_for('admin.crear_usuario'))

    nuevo_estado = 1 if request.form.get('activo') else 0

    cursor = mysql.connection.cursor()
    try:
        cursor.execute("UPDATE user SET activo = %s WHERE id = %s", (nuevo_estado, id))
        mysql.connection.commit()
        estado_texto = 'activado' if nuevo_estado == 1 else 'desactivado'
        flash(f'Usuario {estado_texto} correctamente.', 'success')
    except Exception as e:
        mysql.connection.rollback()
        current_app.logger.error(f'Error al cambiar estado del usuario {id}: {e}')
        flash('No se pudo actualizar el estado del usuario.', 'danger')
    finally:
        cursor.close()

    return redirect(url_for('admin.crear_usuario'))


# ------------------------------
# ELIMINAR USUARIO
# ------------------------------
@admin.route('/eliminar_usuario/<int:id>', methods=['POST'])
@login_required
@admin_required
def eliminar_usuario(id):
    if id == current_user.id:
        flash('No puedes eliminar tu propio usuario.', 'warning')
        return redirect(url_for('admin.crear_usuario'))

    cursor = mysql.connection.cursor()
    try:
        cursor.execute("DELETE FROM user WHERE id = %s", (id,))
        mysql.connection.commit()
        flash('Usuario eliminado exitosamente.', 'success')
    except Exception as e:
        mysql.connection.rollback()
        current_app.logger.error(f'Error al eliminar usuario {id}: {e}')
        flash('Hubo un error al eliminar el usuario.', 'danger')
    finally:
        cursor.close()

    return redirect(url_for('admin.crear_usuario'))


    
ALLOWED_EXTENSIONS = {'zip'}
def archivo_permitido(filename):
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in ALLOWED_EXTENSIONS


# *****************************************************************************************
# ************************* SUBIR CARPETA Y ARCHIVO DE URGENCIAS ***************************
# *****************************************************************************************

@admin.route("/estado_carga_urgencias", methods=["GET"])
@login_required
def estado_carga_urgencias():
    cursor = None
    try:
        conn = mysql.connection
        cursor = conn.cursor()
        
        cursor.execute(
            """
            SELECT estatus_proceso 
            FROM cargas_zip 
            WHERE usuario_id = %s 
            ORDER BY id DESC 
            LIMIT 1
            """,
            (current_user.id,),
        )
        registro = cursor.fetchone()

        if registro and registro[0]:
            return jsonify({"estatus": registro[0]}), 200
        return jsonify({"estatus": "Sin cargas registradas"}), 200

    except Exception as e:
        print(f"❌ Error consultando estado_carga_urgencias: {e}")
        return jsonify({"estatus": f"Error: {str(e)}"}), 200

    finally:
        if cursor:
            cursor.close()


# 💡 FUNCIÓN PRINCIPAL DE PROCESAMIENTO
def ejecutar_procesamiento_urgencias(app, anio, modo_carga, fecha_actualizacion, estatus, estatus_inicio, carpeta_destino, filename, user_id):
    with app.app_context():
        conn = mysql.connection
        cursor = conn.cursor()
        carga_id = None

        try:
            print(f">>> INICIANDO PROCESAMIENTO DIRECTO PARA {filename}")
            cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
            cursor.execute("SET innodb_lock_wait_timeout = 600")

            if modo_carga == "actualizar":
                cursor.execute("DELETE FROM urgencias_registros WHERE anio = %s", (anio,))
                cursor.execute("DELETE FROM urgencias_agregado WHERE anio = %s", (anio,))

            sql_historial = """
                INSERT INTO cargas_zip (nombre_zip, carpeta_destino, usuario_id, estatus_proceso) 
                VALUES (%s, %s, %s, %s)
            """
            cursor.execute(sql_historial, (filename, carpeta_destino, user_id, 'INICIANDO (0%)'))
            carga_id = cursor.lastrowid
            conn.commit()

            procesar_txt_detallado_urgencias(conn, cursor, carga_id, carpeta_destino, anio)

            cursor.execute(
                "UPDATE cargas_zip SET estatus_proceso = %s WHERE id = %s", 
                ('CALCULANDO AGREGADOS (90%)', carga_id)
            )
            conn.commit()
            
            actualizar_urgencias_agregado(cursor, anio)

            cursor.execute(
                """
                INSERT INTO urgencias_control_anual (anio, estatus_inicio, fecha_actualizacion, estatus)
                VALUES (%s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    fecha_actualizacion = VALUES(fecha_actualizacion),
                    estatus_inicio = VALUES(estatus_inicio),
                    estatus = VALUES(estatus)
            """,
                (anio, estatus_inicio, fecha_actualizacion, estatus),
            )

            cursor.execute(
                "UPDATE cargas_zip SET estatus_proceso = %s WHERE id = %s", 
                ('COMPLETADO (100%)', carga_id)
            )
            conn.commit()
            print(f"✅ Urgencias {anio} completado con éxito (ID Carga: {carga_id}).")

        except Exception as e:
            conn.rollback()
            print(f"❌ Error durante el procesamiento de urgencias: {e}")
            if carga_id is not None:
                err_clean = str(e).replace("'", "").replace('"', "")[:100]
                cursor.execute(
                    "UPDATE cargas_zip SET estatus_proceso = %s WHERE id = %s", 
                    (f"ERROR: {err_clean}", carga_id)
                )
                conn.commit()
                
            # Reactivar llaves foráneas antes de propagar la excepción
            cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
            raise e
        finally:
            if cursor:
                cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
                cursor.close()


# 💡 RUTA DE SUBIDA DEL ARCHIVO
@admin.route("/upload_zip_urgencias", methods=["GET", "POST"])
@login_required
def subir_zip_urgencias():
    if request.method == "POST":
        print(">>> PETICIÓN POST RECIBIDA")
        
        anio = int(request.form.get("anio"))
        modo_carga = request.form.get("modo_carga")
        fecha_actualizacion = request.form.get("fecha_actualizacion")
        estatus = request.form.get("estatus")
        estatus_inicio = request.form.get("estatus_inicio")

        file = request.files.get("archivo") or request.files.get("file")

        if not file or file.filename == "":
            flash("No se seleccionó ningún archivo", "danger")
            return redirect(url_for("admin.subir_zip_urgencias"))

        if not archivo_permitido(file.filename):
            flash("Formato de archivo no válido", "danger")
            return redirect(url_for("admin.subir_zip_urgencias"))

        carpeta_nombre = f"urgencias_{anio}"
        carpeta_destino = os.path.join(current_app.root_path, "uploads", carpeta_nombre)

        if modo_carga == "actualizar" and os.path.exists(carpeta_destino):
            shutil.rmtree(carpeta_destino)
        os.makedirs(carpeta_destino, exist_ok=True)

        filename = secure_filename(file.filename)
        zip_path = os.path.join(carpeta_destino, filename)
        file.save(zip_path)

        with zipfile.ZipFile(zip_path, "r") as zip_ref:
            zip_ref.extractall(carpeta_destino)

        app = current_app._get_current_object()
        user_id = current_user.id if hasattr(current_user, "id") else session.get("user_id")

        try:
            ejecutar_procesamiento_urgencias(
                app,
                anio,
                modo_carga,
                fecha_actualizacion,
                estatus,
                estatus_inicio,
                carpeta_destino,
                filename,
                user_id
            )
            flash(f"El archivo para {anio} se ha procesado e insertado correctamente en la base de datos.", "success")
        except Exception as e:
            flash(f"Ocurrió un error al procesar el archivo: {e}", "danger")

        return redirect(url_for("admin.subir_zip_urgencias"))

    return render_template("admin/subir_zip_urgencias.html")


# 💡 FUNCIÓN AUXILIAR PARA ACTUALIZAR PROGRESO SIN BLOQUEOS (DEADLOCKS)
def actualizar_progreso_carga(carga_id, mensaje):
    """Abre y cierra una conexión limpia solo para actualizar el estatus"""
    try:
        conn_progreso = mysql.connection
        cursor_progreso = conn_progreso.cursor()
        cursor_progreso.execute(
            "UPDATE cargas_zip SET estatus_proceso = %s WHERE id = %s",
            (mensaje, carga_id)
        )
        conn_progreso.commit()
        cursor_progreso.close()
    except Exception as e:
        print(f"⚠️ No se pudo actualizar el progreso: {e}")


# 💡 FUNCIÓN DE PROCESAMIENTO E INSERCIÓN POR BLOQUES
def procesar_txt_detallado_urgencias(conn, cursor, carga_id, carpeta_destino, anio_seleccionado):
    cursor.execute("SELECT clues FROM catalogo_unidades")
    clues_validas = set(row[0].upper().strip() for row in cursor.fetchall())

    cursor.execute("DESCRIBE urgencias_registros")
    columnas_db = [
        col[0]
        for col in cursor.fetchall()
        if "auto_increment" not in col[5].lower() and col[0] != "id"
    ]

    path_urg = None
    for root, _, files in os.walk(carpeta_destino):
        for f in files:
            if f.lower().strip() == "urgencias.txt":
                path_urg = os.path.join(root, f)
                break

    if not path_urg:
        raise Exception("No se encontró el archivo urgencias.txt dentro del ZIP")

    df = pd.read_csv(path_urg, sep="|", encoding="utf-8-sig", dtype=str)

    if "CLUES" in df.columns:
        df["CLUES"] = df["CLUES"].str.upper().str.strip()
        df = df[df["CLUES"].isin(clues_validas)].copy()
    else:
        raise Exception("El archivo TXT no contiene la columna 'CLUES'")

    df["anio"] = anio_seleccionado
    df["carga_id"] = carga_id

    for col in columnas_db:
        if col not in df.columns:
            df[col] = None

    df_final = df[columnas_db].copy()

    columnas_hora = ["HORASESTANCIA", "hora_ingreso", "hora_alta"]
    for col_h in columnas_hora:
        if col_h in df_final.columns:
            df_final[col_h] = df_final[col_h].replace(
                ["99:99", "9999", "99:9", " : "], None
            )

    # Convertir correctamente nulos de Pandas a None para MySQL
    df_final = df_final.astype(object).where(pd.notnull(df_final), None)

    bloque_size = 5000
    valores = [tuple(x) for x in df_final.to_numpy()]
    total = len(valores)

    placeholders = ", ".join(["%s"] * len(columnas_db))
    columnas_sql = ", ".join(columnas_db)
    sql = f"INSERT INTO urgencias_registros ({columnas_sql}) VALUES ({placeholders})"

    for i in range(0, total, bloque_size):
        bloque = valores[i : i + bloque_size]
        cursor.executemany(sql, bloque)
        conn.commit()  # Asegura la inserción del bloque de datos
        
        pct = 15 + int(((i + len(bloque)) / total) * 70) if total > 0 else 85
        
        # Actualización de estatus independiente para no colisionar con la transacción
        actualizar_progreso_carga(carga_id, f"CARGANDO REGISTROS ({pct}%)")


# 💡 AGREGADOS Y RESUMEN ANUAL
def actualizar_urgencias_agregado(cursor, anio):
    cursor.execute("DELETE FROM urgencias_agregado WHERE anio = %s", (anio,))

    sql = """
        INSERT INTO urgencias_agregado (
            clues, nombre_unidad, tipologia, mes_estadistico, anio,
            calificada, no_calificada, accidentes, medica, 
            ginecobstetricia, pediatrica, no_especificado, total
        )
        SELECT 
            r.CLUES,
            MAX(cu.nombre_unidad),
            MAX(cu.tipologia),
            r.MES_ESTADISTICO,
            r.anio,
            SUM(CASE WHEN LOCATE('CALIFICADA', tu.Descrip) > 0 AND LOCATE('NO', tu.Descrip) = 0 THEN 1 ELSE 0 END),
            SUM(CASE WHEN LOCATE('NO CALIFICADA', tu.Descrip) > 0 THEN 1 ELSE 0 END),
            SUM(CASE WHEN LOCATE('ACCIDENTES', ma.Descrip) > 0 THEN 1 ELSE 0 END),
            SUM(CASE WHEN ma.Descrip = 'MÉDICA' THEN 1 ELSE 0 END),
            SUM(CASE WHEN LOCATE('GINECO', ma.Descrip) > 0 THEN 1 ELSE 0 END),
            SUM(CASE WHEN ma.Descrip = 'PEDIÁTRICA' THEN 1 ELSE 0 END),
            SUM(CASE WHEN ma.Descrip = 'NO ESPECIFICADO' THEN 1 ELSE 0 END),
            COUNT(*)
        FROM urgencias_registros r
        LEFT JOIN catalogo_unidades cu ON cu.clues = r.CLUES
        LEFT JOIN catalogo_motivo_atencion ma ON r.MOTATE = ma.IDMotAte
        LEFT JOIN catalogo_tipourgencia tu ON r.TIPOURGENCIA = tu.IdTipoUrgencia
        WHERE r.anio = %s
        GROUP BY r.CLUES, r.MES_ESTADISTICO, r.anio
    """
    cursor.execute(sql, (anio,))


#***************************************************************************************
#************************* SUBIR CARPETA Y ARCHIVO DE EGRESOS****************************
#****************************************************************************************
# 💡 RUTA AJAX PARA ESTADO DE CARGA DE EGRESOS
@admin.route("/estado_carga_egresos", methods=["GET"])
@login_required
def estado_carga_egresos():
    cursor = None
    try:
        conn = mysql.connection
        cursor = conn.cursor()
        
        cursor.execute(
            """
            SELECT estatus_proceso 
            FROM cargas_zip 
            WHERE usuario_id = %s 
            ORDER BY id DESC 
            LIMIT 1
            """,
            (current_user.id,),
        )
        registro = cursor.fetchone()

        if registro and registro[0]:
            return jsonify({"estatus": registro[0]}), 200
        return jsonify({"estatus": "Sin cargas registradas"}), 200

    except Exception as e:
        print(f"❌ Error consultando estado_carga_egresos: {e}")
        return jsonify({"estatus": f"Error: {str(e)}"}), 200

    finally:
        if cursor:
            cursor.close()


# 💡 FUNCIÓN AUXILIAR (Asegúrate de tener esta función definida arriba)
def actualizar_progreso_egresos(carga_id, mensaje):
    """Actualiza cargas_zip sin interferir en la transacción principal."""
    try:
        conn_p = mysql.connection
        cursor_p = conn_p.cursor()
        cursor_p.execute(
            "UPDATE cargas_zip SET estatus_proceso = %s WHERE id = %s",
            (mensaje, carga_id)
        )
        conn_p.commit()
        cursor_p.close()
    except Exception as e:
        print(f"⚠️ No se pudo actualizar el progreso: {e}")


# 💡 FUNCIÓN PRINCIPAL DE PROCESAMIENTO DE EGRESOS
def ejecutar_procesamiento_egresos(
    app,
    anio,
    modo_carga,
    fecha_actualizacion,
    estatus,
    estatus_inicio,
    carpeta_destino,
    carpeta_nombre,
    filename,
    user_id,
):
    with app.app_context():
        conn = mysql.connection
        cursor = conn.cursor()
        carga_id = None

        try:
            print(f">>> INICIANDO PROCESAMIENTO DIRECTO PARA EGRESOS: {filename}")
            
            # Desactivar restricciones temporalmente
            cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
            cursor.execute("SET innodb_lock_wait_timeout = 600")

            # 1. Si es modo actualizar, borrar datos previos del año
            if modo_carga == "actualizar":
                cursor.execute("DELETE FROM egresos_registros WHERE anio = %s", (anio,))
                cursor.execute("DELETE FROM procedimientos_registros WHERE anio = %s", (anio,))
                cursor.execute("DELETE FROM egresos_agregado WHERE anio = %s", (anio,))
                cursor.execute("DELETE FROM procedimiento_agregado WHERE anio = %s", (anio,))
                conn.commit()

            # 2. Registrar inicio en historial (Usando %s normal, sin %%)
            sql_historial = """
                INSERT INTO cargas_zip (nombre_zip, carpeta_destino, usuario_id, estatus_proceso)
                VALUES (%s, %s, %s, %s)
            """
            cursor.execute(sql_historial, (filename, carpeta_nombre, user_id, 'INICIANDO (0%)'))
            carga_id = cursor.lastrowid
            conn.commit()

            # 3. Procesar archivos TXT (inserción por lotes con la función actualizada)
            procesar_txt_detallado_egresos(conn, cursor, carga_id, carpeta_destino, anio, modo_carga)

            # 4. Actualizar estado mediante la función auxiliar limpia
            actualizar_progreso_egresos(carga_id, 'CALCULANDO AGREGADOS (90%)')

            # Ejecución de recálculos agregados
            recalcular_procedimiento_agregado(cursor, anio)
            recalcular_egresos_agregado(cursor, anio)

            # 5. Actualizar control anual
            cursor.execute(
                """
                INSERT INTO seul_control_anual (anio, estatus_inicio, fecha_actualizacion, estatus)
                VALUES (%s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    fecha_actualizacion = VALUES(fecha_actualizacion),
                    estatus_inicio = VALUES(estatus_inicio),
                    estatus = VALUES(estatus)
            """,
                (anio, estatus_inicio, fecha_actualizacion, estatus),
            )

            # 6. Marcar como COMPLETADO
            actualizar_progreso_egresos(carga_id, 'COMPLETADO (100%)')
            
            # Confirmar la transacción principal (Agregados y Control Anual)
            conn.commit()
            print(f"✅ Proceso egresos terminado con éxito para {filename}")

        except Exception as e:
            conn.rollback()
            print(f"❌ Error en la carga de egresos: {e}")
            if carga_id is not None:
                err_clean = str(e).replace("'", "").replace('"', "")[:100]
                actualizar_progreso_egresos(carga_id, f"ERROR: {err_clean}")
            
            # Asegurar la restauración de las llaves foráneas antes de lanzar el error
            try:
                cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
            except Exception:
                pass
            raise e

        finally:
            # Restaurar restricciones siempre al finalizar el bloque
            try:
                cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
            except Exception:
                pass
            if cursor:
                cursor.close()


# 💡 RUTA DE SUBIDA PARA EGRESOS
@admin.route("/upload_zip_egresos", methods=["GET", "POST"])
@login_required
def subir_zip_egresos():
    if request.method == "POST":
        anio = int(request.form.get("anio"))
        fecha_actualizacion = request.form.get("fecha_actualizacion")
        estatus = request.form.get("estatus")
        estatus_inicio = request.form.get("estatus_inicio")
        modo_carga = request.form.get("modo_carga")

        file = request.files.get("file") or request.files.get("archivo")

        if not file or file.filename == "":
            flash("No se seleccionó ningún archivo", "danger")
            return redirect(url_for("admin.subir_zip_egresos"))

        if not archivo_permitido(file.filename):
            flash("Formato de archivo no válido", "danger")
            return redirect(url_for("admin.subir_zip_egresos"))

        carpeta_nombre = f"egresos_{anio}"
        carpeta_destino = os.path.join(current_app.root_path, "uploads", carpeta_nombre)

        if modo_carga == "actualizar" and os.path.exists(carpeta_destino):
            shutil.rmtree(carpeta_destino)
        os.makedirs(carpeta_destino, exist_ok=True)

        filename = secure_filename(file.filename)
        zip_path = os.path.join(carpeta_destino, filename)
        file.save(zip_path)

        with zipfile.ZipFile(zip_path, "r") as zip_ref:
            zip_ref.extractall(carpeta_destino)

        app = current_app._get_current_object()
        user_id = current_user.id if hasattr(current_user, "id") else session.get("user_id")

        try:
            ejecutar_procesamiento_egresos(
                app,
                anio,
                modo_carga,
                fecha_actualizacion,
                estatus,
                estatus_inicio,
                carpeta_destino,
                carpeta_nombre,
                filename,
                user_id,
            )
            flash(f"El archivo de Egresos para {anio} se ha procesado e insertado correctamente.", "success")
        except Exception as e:
            flash(f"Ocurrió un error al procesar el archivo: {e}", "danger")

        return redirect(url_for("admin.subir_zip_egresos"))

    return render_template("admin/subir_zip_egresos.html")



# ==============================================================================
# 1. PROCESAMIENTO E INSERCIÓN DE TXT (EGRESOS Y PROCEDIMIENTOS)
# ==============================================================================
def procesar_txt_detallado_egresos(conn, cursor, carga_id, carpeta_destino, anio, modo_carga='agregar', bloque_size=10000):
    import csv
    import os
    print(f"➡️ Iniciando Procesamiento Inteligente de Egresos. Año: {anio}")
    
    egresos_por_id = {}

    def limpiar_dato(valor):
        if valor is None:
            return None
        v = str(valor).strip()
        if v == "" or v.upper() in ["NULL", "NONE"]:
            return None
        return v

    try:
        # --- SECCIÓN 1: EGRESOS ---
        path_egresos = None
        for root, _, files in os.walk(carpeta_destino):
            for archivo in files:
                if archivo.lower() == 'egresos.txt':
                    path_egresos = os.path.join(root, archivo)
                    break

        if path_egresos:
            # Obtener columnas válidas de la tabla egresos_registros en la BD
            cursor.execute("DESCRIBE egresos_registros")
            cols_db_egre = [
                col[0] for col in cursor.fetchall()
                if "auto_increment" not in col[5].lower() and col[0] != "id"
            ]

            with open(path_egresos, 'r', encoding='utf-8-sig') as f:
                lector = csv.DictReader(f, delimiter='|')
                
                # Mapeo de cabeceras del TXT a minúsculas/mayúsculas
                field_map = {c.upper().strip(): c for c in lector.fieldnames}

                bloque = []
                registros_procesados = 0
                
                for fila_dict in lector:
                    fila_clean = {k.upper().strip(): v for k, v in fila_dict.items()}
                    
                    reg_id = limpiar_dato(fila_clean.get('ID'))
                    f_egre = fila_clean.get('EGRESO', '')
                    r_anio = fila_clean.get('ANIO') or (f_egre[:4] if len(str(f_egre)) >= 4 else str(anio))
                    
                    if reg_id:
                        egresos_por_id[str(reg_id)] = r_anio

                    # Construir fila alineada estrictamente a la BD
                    row_data = []
                    for col_sql in cols_db_egre:
                        col_upper = col_sql.upper()
                        
                        if col_sql == 'registro_id':
                            val = reg_id
                        elif col_sql == 'anio':
                            val = r_anio
                        elif col_sql == 'carga_id':
                            val = carga_id
                        else:
                            val = limpiar_dato(fila_clean.get(col_upper))
                            
                            # Normalización SERVICIOEGRE
                            if col_upper == 'SERVICIOEGRE' and val:
                                try:
                                    c_srv = int(float(val))
                                    if 100 <= c_srv <= 199: val = '100'
                                    elif 200 <= c_srv <= 299: val = '200'
                                    elif (300 <= c_srv <= 399) or (700 <= c_srv <= 799): val = '300'
                                    elif 400 <= c_srv <= 499: val = '400'
                                    elif (500 <= c_srv <= 599) or (800 <= c_srv <= 999): val = '500'
                                except Exception:
                                    pass
                                    
                        row_data.append(val)

                    bloque.append(tuple(row_data))
                    
                    if len(bloque) >= bloque_size:
                        placeholders = ", ".join(["%s"] * len(cols_db_egre))
                        sql_egre = f"INSERT INTO egresos_registros ({', '.join(cols_db_egre)}) VALUES ({placeholders})"
                        cursor.executemany(sql_egre, bloque)
                        conn.commit()
                        
                        registros_procesados += len(bloque)
                        actualizar_progreso_egresos(carga_id, f"CARGANDO EGRESOS ({registros_procesados} regs) (30%)")
                        bloque = []

                if bloque: 
                    placeholders = ", ".join(["%s"] * len(cols_db_egre))
                    sql_egre = f"INSERT INTO egresos_registros ({', '.join(cols_db_egre)}) VALUES ({placeholders})"
                    cursor.executemany(sql_egre, bloque)
                    conn.commit()

        # --- SECCIÓN 2: PROCEDIMIENTOS ---
        path_proc = None
        for root, _, files in os.walk(carpeta_destino):
            for archivo in files:
                if archivo.lower() == 'procedimientos.txt':
                    path_proc = os.path.join(root, archivo)
                    break

        if path_proc:
            cursor.execute("DESCRIBE procedimientos_registros")
            cols_db_proc = [
                col[0] for col in cursor.fetchall()
                if "auto_increment" not in col[5].lower() and col[0] != "id"
            ]

            with open(path_proc, 'r', encoding='utf-8-sig') as f:
                lector_p = csv.DictReader(f, delimiter='|')
                
                bloque_p = []
                procs_procesados = 0
                
                for fila_p_dict in lector_p:
                    fila_p_clean = {k.upper().strip(): v for k, v in fila_p_dict.items()}
                    reg_id_proc = limpiar_dato(fila_p_clean.get('ID'))

                    row_p_data = []
                    for col_sql in cols_db_proc:
                        col_upper = col_sql.upper()
                        
                        if col_sql == 'egreso_id':
                            val = reg_id_proc
                        elif col_sql == 'anio':
                            val = fila_p_clean.get('ANIO') or egresos_por_id.get(str(reg_id_proc), str(anio))
                        elif col_sql == 'carga_id':
                            val = carga_id
                        else:
                            val = limpiar_dato(fila_p_clean.get(col_upper))

                        row_p_data.append(val)
                    
                    bloque_p.append(tuple(row_p_data))
                    
                    if len(bloque_p) >= bloque_size:
                        placeholders_p = ", ".join(["%s"] * len(cols_db_proc))
                        sql_proc = f"INSERT INTO procedimientos_registros ({', '.join(cols_db_proc)}) VALUES ({placeholders_p})"
                        cursor.executemany(sql_proc, bloque_p)
                        conn.commit()
                        
                        procs_procesados += len(bloque_p)
                        actualizar_progreso_egresos(carga_id, f"CARGANDO PROCEDIMIENTOS ({procs_procesados} regs) (70%)")
                        bloque_p = []

                if bloque_p: 
                    placeholders_p = ", ".join(["%s"] * len(cols_db_proc))
                    sql_proc = f"INSERT INTO procedimientos_registros ({', '.join(cols_db_proc)}) VALUES ({placeholders_p})"
                    cursor.executemany(sql_proc, bloque_p)
                    conn.commit()

    except Exception as e:
        print(f"❌ Error en procesar_txt_detallado_egresos: {e}")
        raise e
    finally:
        egresos_por_id.clear()


# ==============================================================================
# 2. RECÁLCULO DE AGREGADOS DE PROCEDIMIENTOS
# ==============================================================================
def recalcular_procedimiento_agregado(cursor, anio):
    """
    Recalcula la tabla procedimiento_agregado reutilizando el cursor activo.
    Sanitiza cadenas, hace CAST en los JOINs y soporta anio como INT o STR.
    """
    try:
        anio_str = str(anio)
        print(f"🧹 Limpiando datos de procedimientos para el año {anio_str}...")
        cursor.execute(
            "DELETE FROM procedimiento_agregado WHERE anio = %s OR anio = %s",
            (anio_str, int(anio))
        )

        # 1️⃣ PROCEDIMIENTOS DENTRO DE QUIRÓFANO (QUIROF = 1)
        print(f"⚙️ Calculando procedimientos dentro de quirófano {anio_str}...")
        sql_dentro = """
            INSERT INTO procedimiento_agregado (
                clues, anio, mes,
                med_int_proced_dentro,
                cirugia_proced_dentro,
                gineco_proced_dentro,
                pediatra_proced_dentro,
                otros_proced_dentro,
                total_proced_dentro
            )
            SELECT
                TRIM(UPPER(e.clues)),
                p.anio,
                IFNULL(NULLIF(TRIM(e.MES_ESTADISTICO), ''), '0') AS mes,
                SUM(CASE WHEN TRIM(e.SERVICIOEGRE) = '100' THEN 1 ELSE 0 END),
                SUM(CASE WHEN TRIM(e.SERVICIOEGRE) = '200' THEN 1 ELSE 0 END),
                SUM(CASE WHEN TRIM(e.SERVICIOEGRE) = '400' THEN 1 ELSE 0 END),
                SUM(CASE WHEN TRIM(e.SERVICIOEGRE) = '300' THEN 1 ELSE 0 END),
                SUM(CASE WHEN TRIM(e.SERVICIOEGRE) NOT IN ('100','200','300','400') THEN 1 ELSE 0 END),
                COUNT(*)
            FROM procedimientos_registros p
            JOIN egresos_registros e 
              ON CAST(p.egreso_id AS CHAR) = CAST(e.registro_id AS CHAR) 
             AND (p.anio = %s OR p.anio = %s) 
             AND (e.anio = %s OR e.anio = %s)
            WHERE UPPER(TRIM(p.tipo)) = 'Q'
              AND (p.quirof = 1 OR p.quirof = '1')
              AND (p.anio = %s OR p.anio = %s)
            GROUP BY TRIM(UPPER(e.clues)), p.anio, IFNULL(NULLIF(TRIM(e.MES_ESTADISTICO), ''), '0')

            ON DUPLICATE KEY UPDATE
                med_int_proced_dentro = VALUES(med_int_proced_dentro),
                cirugia_proced_dentro = VALUES(cirugia_proced_dentro),
                gineco_proced_dentro = VALUES(gineco_proced_dentro),
                pediatra_proced_dentro = VALUES(pediatra_proced_dentro),
                otros_proced_dentro = VALUES(otros_proced_dentro),
                total_proced_dentro = VALUES(total_proced_dentro)
        """
        cursor.execute(sql_dentro, (anio_str, int(anio), anio_str, int(anio), anio_str, int(anio)))

        # 2️⃣ PROCEDIMIENTOS FUERA DE QUIRÓFANO (QUIROF = 2)
        print(f"⚙️ Actualizando procedimientos fuera de quirófano {anio_str}...")
        sql_fuera = """
            INSERT INTO procedimiento_agregado (
                clues, anio, mes,
                med_int_proced_fuera,
                cirugia_proced_fuera,
                gineco_proced_fuera,
                pediatra_proced_fuera,
                otros_proced_fuera,
                total_proced_fuera
            )
            SELECT
                TRIM(UPPER(e.clues)),
                p.anio,
                IFNULL(NULLIF(TRIM(e.MES_ESTADISTICO), ''), '0') AS mes,
                SUM(CASE WHEN TRIM(e.SERVICIOEGRE) = '100' THEN 1 ELSE 0 END),
                SUM(CASE WHEN TRIM(e.SERVICIOEGRE) = '200' THEN 1 ELSE 0 END),
                SUM(CASE WHEN TRIM(e.SERVICIOEGRE) = '400' THEN 1 ELSE 0 END),
                SUM(CASE WHEN TRIM(e.SERVICIOEGRE) = '300' THEN 1 ELSE 0 END),
                SUM(CASE WHEN TRIM(e.SERVICIOEGRE) NOT IN ('100','200','300','400') THEN 1 ELSE 0 END),
                COUNT(*)
            FROM procedimientos_registros p
            JOIN egresos_registros e 
              ON CAST(p.egreso_id AS CHAR) = CAST(e.registro_id AS CHAR) 
             AND (p.anio = %s OR p.anio = %s) 
             AND (e.anio = %s OR e.anio = %s)
            WHERE UPPER(TRIM(p.tipo)) = 'Q'
              AND (p.quirof = 2 OR p.quirof = '2')
              AND (p.anio = %s OR p.anio = %s)
            GROUP BY TRIM(UPPER(e.clues)), p.anio, IFNULL(NULLIF(TRIM(e.MES_ESTADISTICO), ''), '0')

            ON DUPLICATE KEY UPDATE
                med_int_proced_fuera = VALUES(med_int_proced_fuera),
                cirugia_proced_fuera = VALUES(cirugia_proced_fuera),
                gineco_proced_fuera = VALUES(gineco_proced_fuera),
                pediatra_proced_fuera = VALUES(pediatra_proced_fuera),
                otros_proced_fuera = VALUES(otros_proced_fuera),
                total_proced_fuera = VALUES(total_proced_fuera)
        """
        cursor.execute(sql_fuera, (anio_str, int(anio), anio_str, int(anio), anio_str, int(anio)))

        # 3️⃣ TOTALES GENERALES
        sql_totales = """
            UPDATE procedimiento_agregado
            SET total_procedimientos_gen = 
                IFNULL(total_proced_dentro, 0) + IFNULL(total_proced_fuera, 0)
            WHERE anio = %s OR anio = %s
        """
        cursor.execute(sql_totales, (anio_str, int(anio)))

        print(f"✅ Cálculos de procedimientos para {anio_str} preparados con éxito.")

    except Exception as e:
        print(f"❌ Error al recalcular procedimientos: {e}")
        raise e



def recalcular_egresos_agregado(cursor, anio):
    """
    Recalcula la tabla egresos_agregado reutilizando el cursor de la transacción activa.
    Soporta tipos de datos heterogéneos y asegura la agregación incluso sin procedimientos.
    """
    try:
        anio_str = str(anio)
        print(f"🧹 Limpiando egresos_agregado para el año {anio_str}...")
        cursor.execute("DELETE FROM egresos_agregado WHERE anio = %s OR anio = %s", (anio_str, int(anio)))

        sql = """
        INSERT INTO egresos_agregado (
            clues, nombre_unidad, anio, mes,
            total_egresos, defunciones, defunciones_48h,
            nacimientos, cesareas, abortos, apeo, total_productos,
            total_procedimientos, dias_estancia_sum, dias_estancia_prom,
            dias_estancia_med_interna, dias_estancia_cirugia, dias_estancia_pediatria,
            dias_estancia_ginecobstetricia, dias_estancia_otros,
            prom_estancia_med_interna, prom_estancia_cirugia, prom_estancia_pediatria,
            prom_estancia_ginecobstetricia, prom_estancia_otros,
            last_updated,
            med_interna, cirugia, pediatria, ginecobstetricia, otros,
            def_48h_med_interna, def_48h_cirugia, def_48h_ginecobstetricia, def_48h_pediatria, def_48h_otros,
            defunciones_med_interna, defunciones_cirugia, defunciones_ginecobstetricia, defunciones_pediatria, defunciones_otros,
            nac_eutocico, nac_distocico, nac_cesarea,
            egresos_48h,
            adolescente_apeo, eventos_obstetricos_adolescentes, porcentaje_adolescente_apeo,
            egresos_med_interna_48h, egresos_cirugia_48h, egresos_pediatria_48h,
            egresos_ginecobstetricia_48h, egresos_otros_48h
        )
        SELECT
            IFNULL(NULLIF(TRIM(e.CLUES), ''), 'SIN_CLUES') AS clues,
            IFNULL(NULLIF(TRIM(c.nombre_unidad), ''), 'SIN NOMBRE') AS nombre_unidad,
            e.anio,
            IFNULL(NULLIF(TRIM(e.MES_ESTADISTICO), ''), '0') AS mes,

            COUNT(*) AS total_egresos,

            -- DEFUNCIONES
            SUM(CASE WHEN CAST(NULLIF(e.MOTEGRE, '') AS UNSIGNED) = 5 THEN 1 ELSE 0 END),
            SUM(CASE WHEN CAST(NULLIF(e.MOTEGRE, '') AS UNSIGNED) = 5 AND CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED) > 2 THEN 1 ELSE 0 END),

            -- NACIMIENTOS
            SUM(CASE WHEN CAST(NULLIF(e.TIPNACI, '') AS UNSIGNED) IN (1,2,3) THEN 1 ELSE 0 END),
            SUM(CASE WHEN CAST(NULLIF(e.TIPNACI, '') AS UNSIGNED) = 3 THEN 1 ELSE 0 END),

            -- ABORTOS
            SUM(CASE WHEN CAST(NULLIF(e.TIPATEN, '') AS UNSIGNED) = 1 THEN 1 ELSE 0 END),

            -- APEO
            SUM(CASE 
                WHEN CAST(NULLIF(e.TIPATEN, '') AS UNSIGNED) IN (1,2)
                 AND CAST(NULLIF(e.PLANFAM, '') AS UNSIGNED) NOT IN (0,88,99)
                THEN 1 ELSE 0 END),

            -- PRODUCTOS Y PROCEDIMIENTOS
            SUM(IFNULL(CAST(NULLIF(e.TOTAL_PRODUCTOS, '') AS UNSIGNED), 0)),
            SUM(IFNULL(proc_sum.total_p, 0)),

            -- ESTANCIA
            SUM(IFNULL(CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED), 0)),
            ROUND(AVG(IFNULL(CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED), 0)), 2),

            -- DIAS ESTANCIA POR SERVICIO
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='100' THEN IFNULL(CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED), 0) ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='200' THEN IFNULL(CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED), 0) ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='300' THEN IFNULL(CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED), 0) ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='400' THEN IFNULL(CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED), 0) ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE) NOT IN ('100','200','300','400') THEN IFNULL(CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED), 0) ELSE 0 END),

            -- PROMEDIO ESTANCIA POR SERVICIO
            ROUND(AVG(CASE WHEN TRIM(e.SERVICIOEGRE)='100' THEN CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED) END), 2),
            ROUND(AVG(CASE WHEN TRIM(e.SERVICIOEGRE)='200' THEN CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED) END), 2),
            ROUND(AVG(CASE WHEN TRIM(e.SERVICIOEGRE)='300' THEN CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED) END), 2),
            ROUND(AVG(CASE WHEN TRIM(e.SERVICIOEGRE)='400' THEN CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED) END), 2),
            ROUND(AVG(CASE WHEN TRIM(e.SERVICIOEGRE) NOT IN ('100','200','300','400') THEN CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED) END), 2),

            NOW(),

            -- DISTRIBUCIÓN POR SERVICIO
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE) = '100' THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE) = '200' THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE) = '300' THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE) = '400' THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE) NOT IN ('100','200','300','400') THEN 1 ELSE 0 END),

            -- DEF 48H POR SERVICIO
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='100' AND CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED)>2 AND CAST(NULLIF(e.MOTEGRE, '') AS UNSIGNED)=5 THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='200' AND CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED)>2 AND CAST(NULLIF(e.MOTEGRE, '') AS UNSIGNED)=5 THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='400' AND CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED)>2 AND CAST(NULLIF(e.MOTEGRE, '') AS UNSIGNED)=5 THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='300' AND CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED)>2 AND CAST(NULLIF(e.MOTEGRE, '') AS UNSIGNED)=5 THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE) NOT IN ('100','200','300','400') AND CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED)>2 AND CAST(NULLIF(e.MOTEGRE, '') AS UNSIGNED)=5 THEN 1 ELSE 0 END),

            -- DEFUNCIONES POR SERVICIO
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='100' AND CAST(NULLIF(e.MOTEGRE, '') AS UNSIGNED)=5 THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='200' AND CAST(NULLIF(e.MOTEGRE, '') AS UNSIGNED)=5 THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='400' AND CAST(NULLIF(e.MOTEGRE, '') AS UNSIGNED)=5 THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='300' AND CAST(NULLIF(e.MOTEGRE, '') AS UNSIGNED)=5 THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE) NOT IN ('100','200','300','400') AND CAST(NULLIF(e.MOTEGRE, '') AS UNSIGNED)=5 THEN 1 ELSE 0 END),

            -- NACIMIENTOS DETALLE
            SUM(CASE WHEN CAST(NULLIF(e.TIPNACI, '') AS UNSIGNED)=1 THEN 1 ELSE 0 END),
            SUM(CASE WHEN CAST(NULLIF(e.TIPNACI, '') AS UNSIGNED)=2 THEN 1 ELSE 0 END),
            SUM(CASE WHEN CAST(NULLIF(e.TIPNACI, '') AS UNSIGNED)=3 THEN 1 ELSE 0 END),

            -- EGRESOS >48H
            SUM(CASE WHEN CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED) > 2 THEN 1 ELSE 0 END),

            -- ADOLESCENTE APEO
            SUM(CASE 
                WHEN CAST(NULLIF(e.TIPATEN, '') AS UNSIGNED) IN (1,2)
                 AND CAST(NULLIF(e.EDAD, '') AS UNSIGNED) BETWEEN 10 AND 19
                 AND CAST(NULLIF(e.CVEEDAD, '') AS UNSIGNED) = 5
                 AND CAST(NULLIF(e.PLANFAM, '') AS UNSIGNED) BETWEEN 1 AND 13
                THEN 1 ELSE 0 END),

            -- EVENTOS OBSTETRICOS ADOLESCENTES
            SUM(CASE 
                WHEN CAST(NULLIF(e.TIPATEN, '') AS UNSIGNED) IN (1,2)
                 AND CAST(NULLIF(e.EDAD, '') AS UNSIGNED) BETWEEN 10 AND 19
                 AND CAST(NULLIF(e.CVEEDAD, '') AS UNSIGNED) = 5
                THEN 1 ELSE 0 END),

            -- PORCENTAJE ADOLESCENTE APEO
            ROUND(
                (SUM(CASE WHEN CAST(NULLIF(e.TIPATEN, '') AS UNSIGNED) IN (1,2) AND CAST(NULLIF(e.EDAD, '') AS UNSIGNED) BETWEEN 10 AND 19 AND CAST(NULLIF(e.CVEEDAD, '') AS UNSIGNED) = 5 AND CAST(NULLIF(e.PLANFAM, '') AS UNSIGNED) BETWEEN 1 AND 13 THEN 1 ELSE 0 END) * 100.0) /
                NULLIF(SUM(CASE WHEN CAST(NULLIF(e.TIPATEN, '') AS UNSIGNED) IN (1,2) AND CAST(NULLIF(e.EDAD, '') AS UNSIGNED) BETWEEN 10 AND 19 AND CAST(NULLIF(e.CVEEDAD, '') AS UNSIGNED) = 5 THEN 1 ELSE 0 END), 0),
            2),

            -- EGRESOS >48H POR SERVICIO
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='100' AND CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED)>2 THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='200' AND CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED)>2 THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='300' AND CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED)>2 THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE)='400' AND CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED)>2 THEN 1 ELSE 0 END),
            SUM(CASE WHEN TRIM(e.SERVICIOEGRE) NOT IN ('100','200','300','400') AND CAST(NULLIF(e.DIAS_ESTA, '') AS UNSIGNED)>2 THEN 1 ELSE 0 END)

        FROM egresos_registros e
        LEFT JOIN catalogo_unidades c ON TRIM(UPPER(e.CLUES)) = TRIM(UPPER(c.clues))
        LEFT JOIN (
            SELECT CAST(pr.egreso_id AS CHAR) AS egreso_id, pr.anio, COUNT(*) AS total_p
            FROM procedimientos_registros pr
            WHERE pr.anio = %s OR pr.anio = %s
            GROUP BY CAST(pr.egreso_id AS CHAR), pr.anio
        ) proc_sum 
        ON CAST(e.registro_id AS CHAR) = proc_sum.egreso_id AND e.anio = proc_sum.anio

        WHERE e.anio = %s OR e.anio = %s

        GROUP BY 
            e.CLUES,
            c.nombre_unidad,
            e.anio,
            e.MES_ESTADISTICO;
        """
        
        cursor.execute(sql, (anio_str, int(anio), anio_str, int(anio)))
        print(f"✅ Cálculos de egresos_agregado para {anio_str} generados correctamente.")

    except Exception as e:
        print(f"❌ Error en recalcular_egresos_agregado: {str(e)}")
        raise e


#********************************************************
#*************  SUBIR SINERHIAS *************************
#********************************************************

@admin.route('/sinerhias', methods=['GET', 'POST'])
@login_required
def subir_sinerhias():

    if request.method == 'POST':

        # 📌 Datos del formulario
        anio = int(request.form.get("anio"))
        modo_carga = request.form.get("modo_carga")
        estatus_inicio = request.form.get("estatus_inicio")
        fecha_actualizacion = request.form.get("fecha_actualizacion")
        estatus = request.form.get("estatus")

        if 'file' not in request.files:
            flash('No hay archivo en la solicitud', 'danger')
            return redirect(url_for('admin.subir_sinerhias'))

        file = request.files['file']

        if file.filename == '':
            flash('No se seleccionó ningún archivo', 'danger')
            return redirect(url_for('admin.subir_sinerhias'))

        if not file.filename.endswith('.xlsx'):
            flash('Solo se permiten archivos .xlsx', 'danger')
            return redirect(url_for('admin.subir_sinerhias'))

        filename = secure_filename(file.filename)

        carpeta_nombre = f"sinerhias_{anio}"
        carpeta_destino = os.path.join(
            current_app.root_path,
            'uploads',
            carpeta_nombre
        )

        # 🔥 Si es actualizar → limpiar carpeta
        if modo_carga == 'actualizar' and os.path.exists(carpeta_destino):
            shutil.rmtree(carpeta_destino)

        os.makedirs(carpeta_destino, exist_ok=True)

        filepath = os.path.join(carpeta_destino, filename)
        file.save(filepath)

        try:

            # 📖 Leer Excel
            df = pd.read_excel(filepath)
            df.columns = [c.lower().strip() for c in df.columns]

            # Validar columnas obligatorias
            columnas_requeridas = [
                'clues',
                'mes'
            ]

            faltantes = [
                col for col in columnas_requeridas
                if col not in df.columns
            ]

            if faltantes:
                flash(
                    f'Faltan columnas obligatorias en el Excel: {", ".join(faltantes)}',
                    'danger'
                )
                return redirect(url_for('admin.subir_sinerhias'))

            conn = mysql.connection
            cursor = conn.cursor()

            # 🔥 Reemplazar información del año completo
            if modo_carga == 'actualizar':
                cursor.execute(
                    "DELETE FROM sinerhias WHERE anio = %s",
                    (anio,)
                )

            insertados = 0
            omitidos = []

            for _, row in df.iterrows():

                clues = str(row['clues']).strip().upper()

                try:
                    mes = int(row['mes'])
                except:
                    omitidos.append(f"{clues} (mes inválido)")
                    continue

                # Validar rango de mes
                if mes < 1 or mes > 12:
                    omitidos.append(f"{clues} (mes {mes} inválido)")
                    continue

                cursor.execute(
                    """
                    SELECT 1
                    FROM egresos_registros
                    WHERE clues = %s
                    LIMIT 1
                    """,
                    (clues,)
                )

                if cursor.fetchone():

                    cursor.execute("""
                        INSERT INTO sinerhias (
                            clues,
                            anio,
                            mes,
                            med_int,
                            cirugia,
                            gineco,
                            pediatria,
                            otros,
                            quirofanos,
                            total,
                            salas_expulsion
                        )
                        VALUES (
                            %s,%s,%s,%s,%s,
                            %s,%s,%s,%s,%s,%s
                        )
                    """, (
                        clues,
                        anio,
                        mes,
                        row.get('med_int', 0),
                        row.get('cirugia', 0),
                        row.get('gineco', 0),
                        row.get('pediatria', 0),
                        row.get('otros', 0),
                        row.get('quirofanos', 0),
                        row.get('total', 0),
                        row.get('salas_expulsion', 0)
                    ))

                    insertados += 1

                else:
                    omitidos.append(clues)

            # 🧠 CONTROL ANUAL
            cursor.execute("""
                INSERT INTO sinerhias_control_anual
                    (
                        anio,
                        estatus_inicio,
                        fecha_actualizacion,
                        estatus
                    )
                VALUES (%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE
                    estatus_inicio = VALUES(estatus_inicio),
                    fecha_actualizacion = VALUES(fecha_actualizacion),
                    estatus = VALUES(estatus)
            """, (
                anio,
                estatus_inicio,
                fecha_actualizacion,
                estatus
            ))

            conn.commit()
            cursor.close()

            mensaje = (
                f"✔ Se insertaron {insertados} registros "
                f"para el año {anio}."
            )

            if omitidos:
                mensaje += (
                    f" ⚠ {len(omitidos)} registros omitidos."
                )

            flash(mensaje, 'success')
            return redirect(url_for('admin.subir_sinerhias'))

        except Exception as e:
            flash(f'Error al procesar el archivo: {e}', 'danger')
            return redirect(url_for('admin.subir_sinerhias'))

    return render_template('admin/subir_sinerhias.html')


# Subir camas no censables

@admin.route('/subir-camas-no-censables', methods=['GET', 'POST'])
@login_required
def subir_camas_no_censables():
    if request.method == 'POST':
        anio = int(request.form.get("anio"))
        modo_carga = request.form.get("modo_carga")
        estatus_inicio = request.form.get("estatus_inicio")
        fecha_actualizacion = request.form.get("fecha_actualizacion")
        estatus = request.form.get("estatus")

        if 'file' not in request.files:
            flash('No hay archivo en la solicitud', 'danger')
            return redirect(url_for('admin.subir_camas_no_censables'))

        file = request.files['file']
        if file.filename == '' or not file.filename.endswith('.xlsx'):
            flash('Seleccione un archivo .xlsx válido', 'danger')
            return redirect(url_for('admin.subir_camas_no_censables'))

        filename = secure_filename(file.filename)
        carpeta_destino = os.path.join(current_app.root_path, 'uploads', f"camas_{anio}")
        
        if modo_carga == 'actualizar' and os.path.exists(carpeta_destino):
            shutil.rmtree(carpeta_destino)
        
        os.makedirs(carpeta_destino, exist_ok=True)
        filepath = os.path.join(carpeta_destino, filename)
        file.save(filepath)

        try:
            # Leer Excel y normalizar nombres de columnas
            df = pd.read_excel(filepath)
            df.columns = [c.lower().strip() for c in df.columns]

            # 🟢 FIX: Rellenar celdas vacías con 0 para evitar valores NaN
            df = df.fillna(0)

            # 🟢 FIX: Eliminar filas donde 'clues' sea 0 o esté vacía
            df = df[df['clues'] != 0]

            conn = mysql.connection
            cursor = conn.cursor()

            if modo_carga == 'actualizar':
                cursor.execute("DELETE FROM camas_no_censables WHERE anio = %s", (anio,))

            insertados = 0
            omitidos = []

            # Función auxiliar segura para convertir valores a int limpiando NaN/Floats
            def to_int(val):
                try:
                    return int(float(val))
                except (ValueError, TypeError):
                    return 0

            for _, row in df.iterrows():
                clues = str(row['clues']).strip().upper()
                
                # Omitir si la CLUES es inválida o vacía
                if not clues or clues == '0' or clues == 'NAN':
                    continue

                mes = to_int(row.get('mes', 0))
                if mes == 0:
                    continue  # Omitir si no hay un mes válido

                # Validar que la CLUES exista en el catálogo
                cursor.execute("SELECT 1 FROM catalogo_unidades WHERE clues = %s LIMIT 1", (clues,))
                
                if cursor.fetchone():
                    cursor.execute("""
                        INSERT INTO camas_no_censables (
                            anio, clues, mes, 
                            hab_urgencias, inh_urgencias, tot_urgencias,
                            hab_observacion, inh_observacion, tot_observacion,
                            hab_cuid_int, inh_cuid_int, tot_cuid_int,
                            hab_cirug_amb, inh_cirug_amb, tot_cirug_amb,
                            hab_quemados, inh_quemados, tot_quemados,
                            hab_lab_parto, inh_lab_parto, tot_lab_parto,
                            hab_recup_pp, inh_recup_pp, tot_recup_pp,
                            hab_recup_pq, inh_recup_pq, tot_recup_pq,
                            hab_uci_adulto, inh_uci_adulto, tot_uci_adulto,
                            hab_uci_ped, inh_uci_ped, tot_uci_ped,
                            hab_otras_areas, inh_otras_areas, tot_otras_areas
                        )
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """, (
                        anio, clues, mes, 
                        to_int(row.get('hab_urgencias', 0)), to_int(row.get('inh_urgencias', 0)), to_int(row.get('tot_urgencias', 0)),
                        to_int(row.get('hab_observacion', 0)), to_int(row.get('inh_observacion', 0)), to_int(row.get('tot_observacion', 0)),
                        to_int(row.get('hab_cuid_int', 0)), to_int(row.get('inh_cuid_int', 0)), to_int(row.get('tot_cuid_int', 0)),
                        to_int(row.get('hab_cirug_amb', 0)), to_int(row.get('inh_cirug_amb', 0)), to_int(row.get('tot_cirug_amb', 0)),
                        to_int(row.get('hab_quemados', 0)), to_int(row.get('inh_quemados', 0)), to_int(row.get('tot_quemados', 0)),
                        to_int(row.get('hab_lab_parto', 0)), to_int(row.get('inh_lab_parto', 0)), to_int(row.get('tot_lab_parto', 0)),
                        to_int(row.get('hab_recup_pp', 0)), to_int(row.get('inh_recup_pp', 0)), to_int(row.get('tot_recup_pp', 0)),
                        to_int(row.get('hab_recup_pq', 0)), to_int(row.get('inh_recup_pq', 0)), to_int(row.get('tot_recup_pq', 0)),
                        to_int(row.get('hab_uci_adulto', 0)), to_int(row.get('inh_uci_adulto', 0)), to_int(row.get('tot_uci_adulto', 0)),
                        to_int(row.get('hab_uci_ped', 0)), to_int(row.get('inh_uci_ped', 0)), to_int(row.get('tot_uci_ped', 0)),
                        to_int(row.get('hab_otras_areas', 0)), to_int(row.get('inh_otras_areas', 0)), to_int(row.get('tot_otras_areas', 0))
                    ))
                    insertados += 1
                else:
                    omitidos.append(clues)

            cursor.execute("""
                INSERT INTO sinerhias_control_anual (anio, estatus_inicio, fecha_actualizacion, estatus)
                VALUES (%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE
                    estatus_inicio = VALUES(estatus_inicio),
                    fecha_actualizacion = VALUES(fecha_actualizacion),
                    estatus = VALUES(estatus)
            """, (anio, estatus_inicio, fecha_actualizacion, estatus))

            conn.commit()
            cursor.close()

            mensaje = f"✔ Se procesaron {insertados} unidades para el año {anio}."
            if omitidos:
                mensaje += f" ⚠ {len(omitidos)} CLUES no se encontraron en el catálogo."

            flash(mensaje, 'success')
            return redirect(url_for('admin.subir_camas_no_censables'))

        except Exception as e:
            flash(f'Error crítico al procesar: {e}', 'danger')
            return redirect(url_for('admin.subir_camas_no_censables'))

    return render_template('admin/subir_camas_no_censables.html')



# Subir equipo medico

@admin.route('/subir-equipo-medico', methods=['GET', 'POST'])
@login_required
def subir_equipo_medico():
    if request.method == 'POST':
        anio = int(request.form.get("anio"))
        modo_carga = request.form.get("modo_carga")
        # Datos de control
        estatus_inicio = request.form.get("estatus_inicio")
        fecha_actualizacion = request.form.get("fecha_actualizacion")
        estatus = request.form.get("estatus")

        if 'file' not in request.files:
            flash('No hay archivo en la solicitud', 'danger')
            return redirect(url_for('admin.subir_equipo_medico'))

        file = request.files['file']
        if file.filename == '' or not file.filename.endswith('.xlsx'):
            flash('Seleccione un archivo .xlsx válido', 'danger')
            return redirect(url_for('admin.subir_equipo_medico'))

        filename = secure_filename(file.filename)
        carpeta_destino = os.path.join(current_app.root_path, 'uploads', f"equipo_{anio}")
        
        if modo_carga == 'actualizar' and os.path.exists(carpeta_destino):
            shutil.rmtree(carpeta_destino)
        
        os.makedirs(carpeta_destino, exist_ok=True)
        filepath = os.path.join(carpeta_destino, filename)
        file.save(filepath)

        try:
            # 1. Leer Excel y limpiar nombres de columnas
            df = pd.read_excel(filepath)
            df.columns = [c.lower().strip() for c in df.columns]

            conn = mysql.connection
            cursor = conn.cursor()

            # 2. Limpieza si es actualización
            if modo_carga == 'actualizar':
                cursor.execute("DELETE FROM equipo_medico WHERE anio = %s", (anio,))

            # 3. Definir la lista de columnas de equipo médico (las que definimos antes)
            # Esto evita intentar insertar columnas que no existen en la DB (como 'nombre unidad')
            columnas_equipo = [
                'mes',
                'arco_c_analogo', 'arco_c_digital', 'bascula_estadimetro', 'bascula_bebe',
                'camilla_radiotransp', 'cardiotocografo', 'carro_rojo_reanim', 'cuna_calor_rad',
                'cuna_calor_rad_foto', 'defibrilador_monit', 'ecocardiografo', 'electrocardiografo',
                'estuche_diag', 'incubadora_fototer', 'incubadora_trasl', 'incubadora_cuidados',
                'lampara_quirurgica_doble', 'lampara_quir_port', 'lampara_quir_senc', 'mesa_quir_obs',
                'mesa_exploracion', 'mesa_quir_gral', 'microscopio_rutina', 'monitor_radiacion',
                'monitor_signos_vit_avanz', 'monitor_signos_neo', 'monitor_signos_bas', 'monitor_traslado',
                'monitor_signos_int', 'monitor_signos_vit_neona', 'monitor_anestesia', 'negatoscopio',
                'refrige_lab', 'sierra_yesos', 'ultrasonido_diag', 'unidad_anestesia_bas', 'ultrasonido_terap',
                'unidad_dental', 'unidad_rx_analogo', 'unidad_rx_dental', 'unidad_rx_digital',
                'unidad_rx_port_ana', 'unidad_rx_port_dig', 'fluoroscopio_dig', 'fluoroscopio_dig_analog',
                'mastografo_digital', 'mastografo_estereo', 'mastografo_estereo_tomosin', 'microscopio_cirugia',
                'resonancia_mag', 'tomografo_128', 'tomografo_16', 'tomografo_32', 'tomografo_64'
            ]

            insertados = 0
            omitidos = []

            for _, row in df.iterrows():
                clues = str(row['clues']).strip().upper()

                # Validar existencia de CLUES
                cursor.execute("SELECT 1 FROM catalogo_unidades WHERE clues = %s LIMIT 1", (clues,))
                
                if cursor.fetchone():
                    # --- CONSTRUCCIÓN DINÁMICA DEL QUERY ---
                    # Solo tomamos las columnas que existan en el row del excel
                    cols_presentes = ['anio', 'clues'] + [
                        c for c in columnas_equipo
                        if c in df.columns and c.isidentifier()
                    ]

                    placeholders = ", ".join(["%s"] * len(cols_presentes))
                    nombres_cols = ", ".join(f"`{c}`" for c in cols_presentes)
                    valores = [anio, clues]
                    for c in cols_presentes[2:]:
                        val = row.get(c)

                        if pd.isna(val):
                            valores.append(None if c == "mes" else 0)
                        else:
                            valores.append(int(float(val)))

                    query = f"INSERT INTO equipo_medico ({nombres_cols}) VALUES ({placeholders})"
                    cursor.execute(query, tuple(valores))
                    
                    insertados += 1
                else:
                    omitidos.append(clues)

            # 4. Registro en control anual (opcional pero recomendado)
            cursor.execute("""
                INSERT INTO sinerhias_control_anual (anio, estatus_inicio, fecha_actualizacion, estatus)
                VALUES (%s,%s,%s,%s)
                ON DUPLICATE KEY UPDATE
                    estatus_inicio = VALUES(estatus_inicio),
                    fecha_actualizacion = VALUES(fecha_actualizacion),
                    estatus = VALUES(estatus)
            """, (anio, estatus_inicio, fecha_actualizacion, estatus))

            conn.commit()
            cursor.close()

            mensaje = f"✔ Se procesaron {insertados} registros de equipo médico para {anio}."
            if omitidos:
                mensaje += f" ⚠ {len(omitidos)} CLUES no encontradas."

            flash(mensaje, 'success')
            return redirect(url_for('admin.subir_equipo_medico'))

        except Exception as e:
            flash(f'Error al procesar el Excel: {e}', 'danger')
            return redirect(url_for('admin.subir_equipo_medico'))

    return render_template('admin/subir_equipo_medico.html')




@admin.route('/cargas', methods=['GET'])
@login_required
def listar_cargas():
    cursor = mysql.connection.cursor(dictionary=True)
    cursor.execute("SELECT * FROM cargas_zip ORDER BY fecha_carga DESC")
    cargas = cursor.fetchall()
    cursor.close()
    return render_template('admin/listar_cargas.html', cargas=cargas)

@admin.route('/activar_carga/<int:carga_id>', methods=['POST'])
@login_required
def activar_carga(carga_id):
    cursor = mysql.connection.cursor()

    # Marcar todas como inactivas primero
    cursor.execute("UPDATE cargas_zip SET estado = 'inactiva'")

    # Activar la seleccionada
    cursor.execute("UPDATE cargas_zip SET estado = 'activa' WHERE id = %s", (carga_id,))
    
    mysql.connection.commit()
    cursor.close()

    flash('Carga activada correctamente.')
    return redirect(url_for('admin.listar_cargas'))

@admin.route('/reportes')
def vista_reportes():
    cursor = mysql.connection.cursor()
    anios_disponibles = []
    unidades_disponibles = []

    # ===================== AÑOS DISPONIBLES (SIMPLE Y DIRECTO) =====================
    try:
        # 1. urgencias_agregado → 'anio'
        cursor.execute("SELECT DISTINCT anio FROM urgencias_agregado WHERE anio IS NOT NULL ORDER BY anio")
        anios_urg = [row[0] for row in cursor.fetchall()]

        # 2. egresos_registros → 'anio' (¡YA EXISTE!)
        cursor.execute("SELECT DISTINCT anio FROM egresos_registros WHERE anio IS NOT NULL ORDER BY anio")
        anios_egr = [row[0] for row in cursor.fetchall()]

        # Combinar sin duplicados
        anios_disponibles = sorted(list(set(anios_urg + anios_egr)))

    except Exception as e:
        print("Error al obtener años:", e)
        # Fallback seguro
        cursor.execute("SELECT DISTINCT anio FROM urgencias_agregado ORDER BY anio")
        anios_disponibles = [row[0] for row in cursor.fetchall()]

    # ===================== UNIDADES DISPONIBLES =====================
    try:
        # 1. urgencias → 'nombre_unidad'
        cursor.execute("SELECT DISTINCT nombre_unidad FROM urgencias_agregado WHERE nombre_unidad IS NOT NULL AND TRIM(nombre_unidad) != ''")
        unidades_urg = [row[0].strip() for row in cursor.fetchall()]

        # 2. egresos → 'CLUES' (es el identificador)
        cursor.execute("SELECT DISTINCT CLUES FROM egresos_registros WHERE CLUES IS NOT NULL AND TRIM(CLUES) != ''")
        clues_egr = [row[0].strip() for row in cursor.fetchall()]

        # OPCIÓN: Si tienes catálogo de CLUES → Nombre, úsalo aquí
        # Pero por ahora: usar CLUES como "unidad"
        unidades_egr = clues_egr

        # Combinar
        unidades_disponibles = sorted(list(set(unidades_urg + unidades_egr)))

    except Exception as e:
        print("Error al obtener unidades:", e)
        cursor.execute("SELECT DISTINCT nombre_unidad FROM urgencias_agregado ORDER BY nombre_unidad")
        unidades_disponibles = [row[0] for row in cursor.fetchall()]

    cursor.close()

    return render_template(
        'reportes/reporte.html',
        anios_disponibles=anios_disponibles or [2023, 2024, 2025],
        unidades_disponibles=unidades_disponibles or []
    )



#********************************************************************
#*****************  CARGAR BASES SIS ********************************
#********************************************************************

@admin.route("/subir_csv_sis", methods=["GET", "POST"])
@login_required
def subir_csv_sis():
   
    if request.method == "POST":
        # 📌 1. Obtención de datos
        file = request.files.get("file")
        anio = request.form.get("anio")
        modo = request.form.get("modo_carga")
        fecha_actualizacion = request.form.get("fecha_actualizacion")
        estatus = request.form.get("estatus")
        estatus_inicio = request.form.get("estatus_inicio")

        if not file or not anio:
            flash("Falta el archivo o el año", "danger")
            return redirect(url_for('subir_csv_sis'))
        
        anio = int(anio)

        try:
            # 📖 2. Lectura y Normalización
            df = pd.read_csv(file, dtype=str) 
            df.columns = [col.strip().lower().replace(" ", "_").replace("ó","o") for col in df.columns]

            conn = mysql.connection
            cursor = conn.cursor()

            # 🏥 3. Filtro de Catálogo (Solo unidades autorizadas)
            cursor.execute("SELECT clues FROM catalogo_unidades")
            clues_validas = set(row[0].upper().strip() for row in cursor.fetchall())

            if 'clues' in df.columns:
                df['clues'] = df['clues'].str.upper().str.strip()
                df = df[df['clues'].isin(clues_validas)].copy()

            # 🧹 4. Limpieza de Datos Críticos
            if "total" in df.columns:
                # Quitamos comas y convertimos a numérico, errores a 0
                df["total"] = df["total"].str.replace(",", "").fillna("0")
            
            if "apartado" in df.columns:
                df["apartado"] = df["apartado"].str[:3]
            if "variable" in df.columns:
                df["variable"] = df["variable"].str[:5]
            
            df["anio"] = anio
            df = df.where(pd.notnull(df), None)

            # 🔓 5. Operaciones de Base de Datos
            cursor.execute("SET FOREIGN_KEY_CHECKS = 0")

            # 🔥 Borrado preventivo
            if modo in ["actualizar", "reemplazar"]:
                cursor.execute("DELETE FROM sis_registros WHERE anio = %s", (anio,))
                cursor.execute("DELETE FROM sis_registros_agregados WHERE anio = %s", (anio,))
                print(f"🧹 Limpieza SIS año {anio} completada.")

            # 🚀 6. Inserción por Bloques (Eficiencia)
            columnas_db = ['anio', 'jurisdiccion', 'municipio', 'clues', 'mes', 'apartado', 'variable', 'total']
            for col in columnas_db:
                if col not in df.columns: df[col] = None

            df_final = df[columnas_db]

            df_final = df_final.replace({np.nan: None})
            df_final = df_final.where(pd.notnull(df_final), None)

            valores = [
                tuple(None if pd.isna(x) else x for x in row)
                for row in df_final.to_numpy()
            ]
            
            sql_ins = f"INSERT INTO sis_registros ({', '.join(columnas_db)}) VALUES ({', '.join(['%s']*len(columnas_db))})"
            
            bloque_size = 10000
            for i in range(0, len(valores), bloque_size):
                cursor.executemany(sql_ins, valores[i : i + bloque_size])

            # ⚙️ 7. Recálculo de Agregados SIS
            cursor.execute("""
                INSERT INTO sis_registros_agregados (
                    anio, mes, clues, nombre_unidad,
                    consultas, especialidad, mental, bucal, diasPaciente,
                    no_medicas, med_interna, cirugia, gineco, pediatria,
                    otros, psiquiatria,
                    laboratorio, rayosx, anatomia, electro, encefa,
                    ultrasonido, tac, rnm, medicas
                )
                SELECT
                    sr.anio, sr.mes, sr.clues, cu.nombre_unidad,
                    SUM(CASE WHEN sr.variable IN ('CON01','CON02','CON03','CON04','CON05','CON06','CON07','CON08','CON09','CON10',
                        'CON11','CON12','CON13','CON14','CON15','CON16','CON17','CON18','CON19','CON20',
                        'CON21','CON22','CON23','CON24','CON25','CON26','CON27','CON28','CON29','CON30',
                        'CON31','CON32','CON33','CON34','CON35','CON36','CON37','CON38','CON39','CON40',
                        'CON41','CON42','CON43','CON44','CON45','CON46','CON47','COD01','COD02')
                    THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable IN (
                        'CES01','CES02','CES03','CES04','CES05','CES06','CES07',
                        'CES08','CES09','CES10','CES11','CES12','CES13','CES14',
                        'CES15','CES16','CES17','CES18',
                        'HPC03','HPC04','HPC05','HPC08','HPC10','HPC11','HPC12',
                        'HPC15','HPC17','HPC18','HPC19','HPC22','HPC24','HPC25',
                        'HPC26','HPC29')
                    THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable IN ('CPP07','CPP14','HPC06','HPC13','HPC20','HPC27') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable IN ('CPP06','CPP13','HPC09','HPC16','HPC23','HPC30','COD01','COD02') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable IN ('HOS01','HOS02','HOS03','HOS04','HOS05','HPH12') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable IN (
                        'CNM01','CNM02','CNM03','CNM04','CNM05','CNM06','CNM07','CNM08','CNM09','CNM10',
                        'CNM11','CNM12','CNM13','CNM14','CNM15','CNM16','CNM17','CNM18','CNM19','CNM20',
                        'CNM21','CNM22','CNM23','CNM24','CNM25','CNM26','CNM27','CNM28','CNM29','CNM30',
                        'CNM31','CNM32','CNM33','CNM34','CNM35','CNM36','CNM37')
                    THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable = 'HOS02' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable = 'HOS01' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable = 'HOS04' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable = 'HOS03' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable = 'HOS05' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable = 'HPH12' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable IN ('LAB01', 'LAB03', 'LAB05','LAB07', 'LAB09') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable = 'LRX01' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable = 'LAP01' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable = 'LOE01' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable IN ('LEN01','HPE10') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable = 'LUS01' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable = 'LTC01' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    SUM(CASE WHEN sr.variable = 'RSM01' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
                    (
                        SUM(CASE WHEN sr.variable IN ('CON01','CON02','CON03','CON04','CON05','CON06','CON07','CON08','CON09','CON10','CON11','CON12','CON13','CON14','CON15','CON16','CON17','CON18','CON19','CON20','CON21','CON22','CON23','CON24','CON25','CON26','CON27','CON28','CON29','CON30','CON31','CON32','CON33','CON34','CON35','CON36','CON37','CON38','CON39','CON40','CON41','CON42','CON43','CON44','CON45','CON46','CON47','COD01','COD02') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END)
                        -
                        (
                            SUM(CASE WHEN sr.variable IN ('CES01','CES02','CES03','CES04','CES05','CES06','CES07','CES08','CES09','CES10','CES11','CES12','CES13','CES14','CES15','CES16','CES17','CES18','HPC03','HPC04','HPC05','HPC08','HPC10','HPC11','HPC12','HPC15','HPC17','HPC18','HPC19','HPC22','HPC24','HPC25','HPC26','HPC29') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END) +
                            SUM(CASE WHEN sr.variable IN ('CPP07','CPP14','HPC06','HPC13','HPC20','HPC27') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END) +
                            SUM(CASE WHEN sr.variable IN ('CPP06','CPP13','HPC09','HPC16','HPC23','HPC30','COD01','COD02') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END) +
                            SUM(CASE WHEN sr.variable IN ('CNM01','CNM02','CNM03','CNM04','CNM05','CNM06','CNM07','CNM08','CNM09','CNM10','CNM11','CNM12','CNM13','CNM14','CNM15','CNM16','CNM17','CNM18','CNM19','CNM20','CNM21','CNM22','CNM23','CNM24','CNM25','CNM26','CNM27','CNM28','CNM29','CNM30','CNM31','CNM32','CNM33','CNM34','CNM35','CNM36','CNM37') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END)
                        )
                    )
                FROM sis_registros sr
                LEFT JOIN catalogo_unidades cu ON sr.clues = cu.clues
                WHERE sr.anio = %s
                GROUP BY sr.anio, sr.mes, sr.clues, cu.nombre_unidad
            """, (anio,))

            # 📊 8. Control Anual (Actualiza el encabezado)
            cursor.execute("""
                INSERT INTO sis_control_anual (anio, estatus_inicio, fecha_actualizacion, estatus)
                VALUES (%s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    fecha_actualizacion = VALUES(fecha_actualizacion),
                    estatus_inicio = VALUES(estatus_inicio),
                    estatus = VALUES(estatus)
            """, (anio, estatus_inicio, fecha_actualizacion, estatus))

            # ✅ 9. COMMIT FINAL
            conn.commit()
            flash(f"Base SIS {anio} procesada con éxito (Filtrada por catálogo).", "success")

        except Exception as e:
            if 'conn' in locals(): conn.rollback()
            flash(f"Error al procesar SIS: {str(e)}", "danger")
            print(f"❌ Error SIS: {e}")
        finally:
            if 'cursor' in locals():
                cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
                cursor.close()

        return redirect(url_for('admin.subir_csv_sis'))

    return render_template("admin/subir_csv_sis.html")


#********************************************************************
#*****************  ELIMINAR BASES SIS ********************************
#********************************************************************

@admin.route("/eliminar_csv_sis", methods=["POST"])
@login_required
def eliminar_csv_sis():

    anio = request.form.get("anio_eliminar")

    if not anio:
        flash("Debes seleccionar un año para eliminar.", "danger")
        return redirect(url_for("admin.subir_csv_sis"))

    conn = None
    cursor = None

    try:
        anio = int(anio)

        conn = mysql.connection
        cursor = conn.cursor()

        # Desactivar temporalmente las restricciones FK
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0")

        # 1. Eliminar registros principales de Hospitalización / SIS General
        cursor.execute(
            "DELETE FROM sis_registros WHERE anio = %s",
            (anio,)
        )
        registros_eliminados = cursor.rowcount

        # 2. Eliminar registros agregados de Hospitalización / SIS General
        cursor.execute(
            "DELETE FROM sis_registros_agregados WHERE anio = %s",
            (anio,)
        )
        agregados_eliminados = cursor.rowcount

        # 3. Eliminar control anual de Hospitalización / SIS General
        cursor.execute(
            "DELETE FROM sis_control_anual WHERE anio = %s",
            (anio,)
        )
        control_eliminado = cursor.rowcount

        # Reactivar restricciones FK antes del commit
        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")

        conn.commit()

        flash(
            f"Base SIS General (Hospitalización) del año {anio} eliminada correctamente. "
            f"Registros: {registros_eliminados}, "
            f"agregados: {agregados_eliminados}, "
            f"control anual: {control_eliminado}.",
            "success"
        )

    except ValueError:
        flash("El año seleccionado no es válido.", "danger")

    except Exception as e:
        if conn is not None:
            conn.rollback()

        # Reactivar restricciones FK en caso de error si la conexión sigue viva
        if cursor is not None:
            try:
                cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
            except Exception:
                pass

        flash(
            f"Error al eliminar la base SIS General del año {anio}: {str(e)}",
            "danger"
        )

        print(f"❌ Error eliminando SIS General {anio}: {e}")

    finally:
        if cursor is not None:
            cursor.close()

    return redirect(url_for("admin.subir_csv_sis"))


# *****************************************************************
# ********** CARGAR SIS PRIMER NIVEL *****************************
# *****************************************************************

# 💡 1. RUTA PARA MONITOREAR EL AVANCE CON AJAX
@admin.route("/estado_carga_sis_primer_nivel", methods=["GET"])
@login_required
def estado_carga_sis_primer_nivel():
    cursor = None
    try:
        conn = mysql.connection
        cursor = conn.cursor()

        user_id = (
            current_user.id
            if hasattr(current_user, "id")
            else session.get("user_id")
        )

        cursor.execute(
            """
            SELECT estatus_proceso 
            FROM cargas_sis_primer_nivel 
            WHERE usuario_id = %s 
            ORDER BY id DESC 
            LIMIT 1
            """,
            (user_id,),
        )
        registro = cursor.fetchone()

        if registro and registro[0]:
            return jsonify({"estatus": registro[0]}), 200
        return jsonify({"estatus": "Sin cargas registradas"}), 200

    except Exception as e:
        print(
            f"❌ Error consultando estado_carga_sis_primer_nivel: {str(e)}"
        )
        return jsonify({"estatus": f"Error: {str(e)}"}), 200

    finally:
        if cursor:
            cursor.close()


# 💡 2. FUNCIÓN DE PROCESAMIENTO ASÍNCRONO EN SEGUNDO PLANO
def ejecutar_procesamiento_sis_primer_nivel(
    app,
    anio,
    modo_carga,
    fecha_actualizacion,
    estatus,
    estatus_inicio,
    csv_path,
    filename,
    user_id,
):
    with app.app_context():
        conn = mysql.connection
        cursor = conn.cursor()
        carga_id = None

        try:
            print(f">>> INICIANDO PROCESAMIENTO SIS PRIMER NIVEL: {filename}")

            # Registramos el inicio de la carga
            sql_historial = """
                INSERT INTO cargas_sis_primer_nivel (nombre_archivo, usuario_id, estatus_proceso) 
                VALUES (%s, %s, 'INICIANDO (0%%%%)')
            """
            cursor.execute(sql_historial, (filename, user_id))
            carga_id = cursor.lastrowid
            conn.commit()

            # Optimizaciones de rendimiento de MySQL
            cursor.execute("SET FOREIGN_KEY_CHECKS = 0")
            cursor.execute("SET UNIQUE_CHECKS = 0")
            cursor.execute("SET AUTOCOMMIT = 0")

            # Limpieza previa si es reemplazo
            if modo_carga in ["actualizar", "reemplazar", "reemplazar_anio", "reemplazar año"]:
                cursor.execute(
                    "UPDATE cargas_sis_primer_nivel SET estatus_proceso = 'LIMPIANDO DATOS PREVIOS (5%%%%)' WHERE id = %s",
                    (carga_id,),
                )
                conn.commit()

                # Borrar registros de la tabla detallada
                cursor.execute(
                    "DELETE FROM sis_registros_primer_nivel WHERE anio = %s",
                    (anio,),
                )
                # Borrar registros de la tabla agregada
                cursor.execute(
                    "DELETE FROM sis_registros_agregados_primer_nivel WHERE anio = %s",
                    (anio,),
                )
                conn.commit() # 👈 OBLIGATORIO: Asegura que el DELETE se aplique en MySQL inmediatamente
                print(f"🗑️ Datos eliminados del año {anio} correctamente para modo: {modo_carga}")

            # Carga por fragmentos
            procesar_csv_detallado_sis(conn, cursor, carga_id, csv_path, anio)

            # Recálculo de la tabla de agregados
            cursor.execute(
                "UPDATE cargas_sis_primer_nivel SET estatus_proceso = 'CALCULANDO AGREGADOS (85%%%%)' WHERE id = %s",
                (carga_id,),
            )
            conn.commit()

            actualizar_sis_agregado_primer_nivel(cursor, anio)

            # Control anual
            cursor.execute(
                """
                INSERT INTO sis_control_anual_primer_nivel (anio, estatus_inicio, fecha_actualizacion, estatus)
                VALUES (%s, %s, %s, %s)
                ON DUPLICATE KEY UPDATE
                    fecha_actualizacion = VALUES(fecha_actualizacion),
                    estatus_inicio = VALUES(estatus_inicio),
                    estatus = VALUES(estatus)
            """,
                (anio, estatus_inicio, fecha_actualizacion, estatus),
            )

            cursor.execute(
                "UPDATE cargas_sis_primer_nivel SET estatus_proceso = 'COMPLETADO (100%%%%)' WHERE id = %s",
                (carga_id,),
            )
            conn.commit()
            print(
                f"✅ SIS Primer Nivel {anio} completado con éxito (ID Carga: {carga_id})."
            )

        except Exception as e:
            conn.rollback()
            print(f"❌ Error durante el procesamiento del SIS: {str(e)}")
            if carga_id is not None:
                err_clean = str(e).replace("'", "").replace('"', "")[:100]
                cursor.execute(
                    "UPDATE cargas_sis_primer_nivel SET estatus_proceso = %s WHERE id = %s",
                    (f"ERROR: {err_clean}", carga_id),
                )
                conn.commit()
        finally:
            cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
            cursor.execute("SET UNIQUE_CHECKS = 1")
            cursor.execute("SET AUTOCOMMIT = 1")
            cursor.close()
            if os.path.exists(csv_path):
                os.remove(csv_path)


# 💡 3. PROCESAMIENTO Y LECTURA DEL CSV CON CHUNKS
def procesar_csv_detallado_sis(conn, cursor, carga_id, csv_path, anio):
    cursor.execute("SELECT clues FROM catalogo_unidades_primer_nivel")
    clues_validas = set(
        row[0].upper().strip() for row in cursor.fetchall() if row[0]
    )

    columnas_db = [
        "anio",
        "jurisdiccion",
        "municipio",
        "clues",
        "mes",
        "apartado",
        "variable",
        "total",
    ]
    placeholders = ", ".join(["%s"] * len(columnas_db))
    sql_ins = f"INSERT INTO sis_registros_primer_nivel ({', '.join(columnas_db)}) VALUES ({placeholders})"

    # Contar total de filas para calcular el porcentaje
    total_lineas = sum(1 for _ in open(csv_path, encoding="utf-8")) - 1
    if total_lineas <= 0:
        total_lineas = 1

    chunksize = 20000
    filas_procesadas = 0

    for chunk in pd.read_csv(csv_path, chunksize=chunksize, dtype=str):
        chunk.columns = [
            col.strip().lower().replace(" ", "_").replace("ó", "o")
            for col in chunk.columns
        ]

        if "clues" in chunk.columns:
            chunk["clues"] = chunk["clues"].str.upper().str.strip()
            chunk = chunk[chunk["clues"].isin(clues_validas)].copy()

        if not chunk.empty:
            if "total" in chunk.columns:
                chunk["total"] = (
                    chunk["total"].str.replace(",", "", regex=False).fillna("0")
                )
            else:
                chunk["total"] = "0"

            if "apartado" in chunk.columns:
                chunk["apartado"] = chunk["apartado"].str[:3]
            if "variable" in chunk.columns:
                chunk["variable"] = chunk["variable"].str[:5]

            chunk["anio"] = anio

            for col in columnas_db:
                if col not in chunk.columns:
                    chunk[col] = None

            df_final = chunk[columnas_db].replace({np.nan: None})
            valores = [tuple(x) for x in df_final.to_numpy()]

            cursor.executemany(sql_ins, valores)
            conn.commit()

        filas_procesadas += len(chunk)
        pct = 10 + int((filas_procesadas / total_lineas) * 70)

        cursor.execute(
            "UPDATE cargas_sis_primer_nivel SET estatus_proceso = %s WHERE id = %s",
            (f"CARGANDO REGISTROS ({pct}%%%%)", carga_id),
        )
        conn.commit()


# 💡 4. CÁLCULO DE AGREGADOS
def actualizar_sis_agregado_primer_nivel(cursor, anio):
    # 1. Limpiar agregados anteriores del año procesado
    cursor.execute(
        "DELETE FROM sis_registros_agregados_primer_nivel WHERE anio = %s",
        (anio,),
    )

    # 2. Re-calcular con las nuevas columnas incluidas
    sql = """
        INSERT INTO sis_registros_agregados_primer_nivel (
            anio, mes, clues, nombre_unidad, jurisdiccion, municipio,
            consultas, mental, bucal, embarazadas,
            planificacion_familiar, detecciones, tamiz,
            detecciones_cardiometabolicas, orientacion_lac_des_obe, orientacion_eda_ira
        )
        SELECT
            sr.anio, sr.mes, sr.clues, cu.nombre_unidad, sr.jurisdiccion, sr.municipio,
            
            -- Consultas y Atenciones previas
            SUM(CASE WHEN sr.variable IN ('CON01','CON02','CON03','CON04','CON05','CON06','CON07','CON08','CON09','CON10','CON11','CON12','CON13','CON14','CON15','CON16','CON17','CON18','CON19','CON20','CON21','CON22','CON23','CON24','CON25','CON26','CON27','CON28','CON29','CON30','CON31','CON32','CON33','CON34','CON35','CON36','CON37','CON38','CON39','CON40','CON41','CON42','CON44','CON45','CON47','COD01','COD02') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
            SUM(CASE WHEN sr.variable IN ('CPP07','CPP14') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
            SUM(CASE WHEN sr.variable IN ('CPP06','CPP13','COD01','COD02') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
            SUM(CASE WHEN sr.variable IN ('EMB01','EMB02','EMB03','EMB04','EMB05','EMB06') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
            SUM(CASE WHEN sr.variable IN ('PFC01','PFC02','PFC03','PFC04','PFC05','PFC06','PFC07','PFC08','PFC10','PFC11','PFC12','PFC13','PFC14','PFC15','PFC16','PFC17','PFC19','PFC20','PFC21','PFC22','PFC23','PFC24','PFC25','PFC26','PFC27','PFC28','PFC29','PFC30','PFC31','PFC32') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
            SUM(CASE WHEN sr.variable IN ('DET01','DET02','DET03','DET04','DET05','DET06','DET07','DET08','DET09','DET11','DET12','DET16','DET17','DET18','DET19','DET21','DET22','DET25','DET26','DET27','DET28','DET29','DET30','DET31','DET33','DET34','DET35','DET36','DET39','DET40','DET42','DET43','DET44','DET45','DET47','DET50','DET51','DET52','DET53','DET54','DET57','DET58','DET59','DET60','DET61','DET62','DET63','DET64','DET73','DET74','DET85','DET86','DET87','DET88','DET89','DET90','DET91','DET92','DET93','DET94','DET95','DET96','DET97','DET98','DET99','DT001','DT002','DT003','DT004','DT005','DT006','DT007','DT008','DT009','DT010','DT011','DT012','DT013','DT014','DT015','DT016','DT017','DT018','DT019','DT020','DT021','DT022','DT023','DT024','DT025','DT026','DT027','DT028','DT030','DT031','DT032','DT033','DT034','DT035','DT036','DT037','DT038','DT039','DT040','DT041','DT042','DT043','DT044','DT045','DT046','DT047','DT048','DT049','DT050','DT051','DT053','DT054','DT055','DT056','DT059','DT060','DT061','DT062','DT063','DT064','DT065','DT066','DT067','DT068','DT069','DT070','DT071','DT072','DT073','DT074','DT075','DT076','DT077','DT078','DT079','DT080','DT081','DT082','DT083','DT084','DT085','DT086','DT087','DT088','DT089','DT090','DT091','DT092','DT093','DT094','DT095','DT096','DT097','DT098','DT099','DT100','DT101','DT102','DT103','DT104','DT105','DT106','DT107','DT108','DT109','DT110','DT111','DT112','DT113','DT114','DT115','DT116','DT117','DT118','DT119','DT120','DT121','DT122','DT123','DT124','DT125','DT126','DT127','DT128','DT129','DT130','DT131','DT132','DT133','DT134','DT135','DT136','DT137','DT138','DT139','DT140','DT141','DT142','DT143','DT144','DT145','DT146','DT147','DT148','DT149','DT150','DT151','DT152','DT153','DT154','DT155','DT156','DT157','DT158','DT159','DT160','DT161','DT162','DT163','DT165','DT166','DT167','DT168','DT169','DT170','DT171','DT172','DT173','DT174','DT175','DT176','DT177','DT178','DTE01','DTE02','DTE03','DTE04','DTE05','DTE06','DTE07','DTE08','DTE09','DTE10','DTE11','DTE12','DTE14','DTE15','DTE16','DTE17','DTE18','DTE19','DTE20','DTE21','DTE22','DTE23','DTE24','DTE25','DTE32','DTE33','DTE37','DTE38','DTE40','DTE41','DTE42','DTE43','DTE44','DTE45','DTE46','DTE47','DTE48','DTE49','DTE56','DTE57','DTE61','DTE62','DTE64','DTE65','DTE66','DTE67','DTE68','DTE69','DTE70','DTE71','DTE72','DTE73','DTE74','DTE75','DTE76','DTE77','DTE78','DTE79','DTE80','DTE81','DTE82','DTE83','DTE84','DTE85','DTE86','DTE87','DTE88','DTE89','DTE90','DTE91','DTE92','DTE93','DTE94','DTE95','DTE96','DTE97','DTE98','DTE99') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
            SUM(CASE WHEN sr.variable = 'RNL06' THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
            
            -- 🆕 NUEVAS COLUMNAS: Ajusta las claves de 'IN (...)' según tus códigos de variable del SIS
            SUM(CASE WHEN sr.variable IN ('DET01', 'DET02','DET03','DET04','DET25','DET26', 'DET27', 'DET28','DET50','DET51','DET52','DET53','DET58','DET59','DET60','DET61') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
            SUM(CASE WHEN sr.variable IN ('MAC07', 'MAC08','MAC09','MAC11','MAC12') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END),
            SUM(CASE WHEN sr.variable IN ('MAC01', 'MAC02') THEN CAST(sr.total AS UNSIGNED) ELSE 0 END)

        FROM sis_registros_primer_nivel sr
        LEFT JOIN catalogo_unidades_primer_nivel cu ON sr.clues = cu.clues
        WHERE sr.anio = %s
        GROUP BY sr.anio, sr.mes, sr.clues, cu.nombre_unidad, sr.jurisdiccion, sr.municipio
    """
    cursor.execute(sql, (anio,))


# 💡 5. RUTA PRINCIPAL DE SUBIDA (Lanza el hilo secundario)
@admin.route("/subir_csv_sis_primer_nivel", methods=["GET", "POST"])
@login_required
def subir_csv_sis_primer_nivel():
    if request.method == "POST":
        file = request.files.get("file") or request.files.get("archivo")
        
        if not file or file.filename == "":
            flash("No se seleccionó ningún archivo CSV", "danger")
            return redirect(url_for("admin.subir_csv_sis_primer_nivel"))

        # 🔑 1. EXTRAER TODOS LOS CAMPOS ANTES DE CREAR EL HILO
        anio = int(request.form.get("anio"))
        # Sanitizamos el modo_carga limpiando espacios y pasándolo a minúsculas
        modo_carga = str(request.form.get("modo_carga", "")).strip().lower() 
        fecha_actualizacion = request.form.get("fecha_actualizacion")
        estatus = request.form.get("estatus")
        estatus_inicio = request.form.get("estatus_inicio")

        carpeta_destino = os.path.join(
            current_app.root_path, "uploads", f"sis_primer_nivel_{anio}"
        )
        os.makedirs(carpeta_destino, exist_ok=True)

        filename = secure_filename(file.filename)
        csv_path = os.path.join(carpeta_destino, filename)
        file.save(csv_path)

        app = current_app._get_current_object()
        user_id = (
            current_user.id
            if hasattr(current_user, "id")
            else session.get("user_id")
        )

        # 🔑 2. PASAR LAS VARIABLES LOCALES YA EXTRAÍDAS
        thread = threading.Thread(
            target=ejecutar_procesamiento_sis_primer_nivel,
            args=(
                app,
                anio,
                modo_carga,
                fecha_actualizacion,
                estatus,
                estatus_inicio,
                csv_path,
                filename,
                user_id,
            ),
        )
        thread.start()

        flash(
            "El archivo se subió con éxito y se está procesando en segundo plano.",
            "info",
        )
        return redirect(url_for("admin.subir_csv_sis_primer_nivel"))

    return render_template("admin/subir_csv_sis_primer_nivel.html")





@admin.route("/eliminar_csv_sis_primer_nivel", methods=["POST"])
@login_required
def eliminar_csv_sis_primer_nivel():

    anio = request.form.get("anio_eliminar")

    if not anio:
        flash("Debes seleccionar un año para eliminar en Primer Nivel.", "danger")
        return redirect(url_for("admin.subir_csv_sis_primer_nivel"))

    conn = None
    cursor = None

    try:
        anio = int(anio)

        conn = mysql.connection
        cursor = conn.cursor()

        # Desactivar restricciones FK temporalmente
        cursor.execute("SET FOREIGN_KEY_CHECKS = 0")

        # 1. Eliminar registros de Primer Nivel
        cursor.execute(
            "DELETE FROM sis_registros_primer_nivel WHERE anio = %s",
            (anio,)
        )
        registros_eliminados = cursor.rowcount

        # 2. Eliminar registros agregados de Primer Nivel
        cursor.execute(
            "DELETE FROM sis_registros_agregados_primer_nivel WHERE anio = %s",
            (anio,)
        )
        agregados_eliminados = cursor.rowcount

        # 3. Eliminar control anual de Primer Nivel
        cursor.execute(
            "DELETE FROM sis_control_anual_primer_nivel WHERE anio = %s",
            (anio,)
        )
        control_eliminado = cursor.rowcount

        # Reactivar restricciones FK
        cursor.execute("SET FOREIGN_KEY_CHECKS = 1")

        conn.commit()

        flash(
            f"Base SIS Primer Nivel del año {anio} eliminada correctamente. "
            f"Registros: {registros_eliminados}, "
            f"agregados: {agregados_eliminados}, "
            f"control anual: {control_eliminado}.",
            "success"
        )

    except ValueError:
        flash("El año seleccionado no es válido.", "danger")

    except Exception as e:
        if conn is not None:
            conn.rollback()

        if cursor is not None:
            try:
                cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
            except Exception:
                pass

        flash(
            f"Error al eliminar la base SIS Primer Nivel del año {anio}: {str(e)}",
            "danger"
        )

        print(f"❌ Error eliminando SIS Primer Nivel {anio}: {e}")

    finally:
        if cursor is not None:
            cursor.close()

    return redirect(url_for("admin.subir_csv_sis_primer_nivel"))




#*****************************************************************
#**********  CARGAR AGENDAS **************************************
#*****************************************************************

@admin.route('/subir-imagenes-agenda', methods=['GET', 'POST'])
@login_required
def subir_imagenes_agenda():
    if request.method == 'POST':
        # Nota: Asegúrate de que el input en tu HTML tenga multiple
        archivos = request.files.getlist('carpeta_imagenes')
        
        # Ajustamos la ruta destino a la carpeta de imágenes
        ruta_destino = os.path.join(current_app.root_path, 'static', 'img', 'agenda')

        archivos_ordenados = sorted(archivos, key=lambda x: x.filename)
        
        # 1. Limpieza de imágenes previas
        if os.path.exists(ruta_destino):
            shutil.rmtree(ruta_destino)
        os.makedirs(ruta_destino)
        
        # 2. Procesar imágenes
        count = 0
        for archivo in archivos:
            if archivo and archivo.filename.lower().endswith(('.webp', '.jpg', '.jpeg', '.png')):
               
                nombre_base = os.path.basename(archivo.filename)    
                nombre_limpio = nombre_base.replace('/', '_').replace('\\', '_').replace(' ', '_')    
                nombre_seguro = secure_filename(nombre_limpio)
                ruta_final = os.path.join(ruta_destino, nombre_seguro)
                archivo.save(ruta_final)
                count += 1
        
        flash(f'¡Éxito! Se han guardado {count} imágenes para el libro.', 'success')
        return redirect(url_for('admin.subir_imagenes_agenda'))
        
    return render_template('admin/subir_imagenes_agenda.html')



@admin.route('/eliminar-imagenes-agenda', methods=['POST'])
@login_required
def eliminar_imagenes_agenda():
    # Esto detecta automáticamente /var/www/html/indicador_hospitalario/static/img/agenda
    base_dir = current_app.root_path
    folder_path = os.path.join(base_dir, 'static', 'img', 'agenda')
    
    # Debug: Imprime en la consola del servidor para ver dónde está buscando realmente
    print(f"Buscando carpeta en: {folder_path}")

    try:
        if os.path.exists(folder_path):
            # Limpiamos el contenido sin borrar la carpeta 'agenda' misma
            for filename in os.listdir(folder_path):
                file_path = os.path.join(folder_path, filename)
                if os.path.isfile(file_path) or os.path.islink(file_path):
                    os.unlink(file_path)
                elif os.path.isdir(file_path):
                    shutil.rmtree(file_path)
            
            flash('Imágenes eliminadas correctamente.', 'success')
        else:
            # Si no existe, la creamos para evitar futuros errores
            os.makedirs(folder_path, exist_ok=True)
            flash('La carpeta no existía, pero ha sido creada.', 'info')
            
    except Exception as e:
        flash(f'Error de permisos o sistema: {str(e)}', 'danger')

    # IMPORTANTE: Verifica que 'admin.subir_imagenes_agenda' sea la función 
    # que renderiza el formulario original.
    return redirect(url_for('admin.subir_imagenes_agenda'))




@admin.route('/upload_abortos', methods=['GET', 'POST'])
@login_required
def subir_csv_abortos():
    if request.method == 'POST':

        file = request.files.get("file")
        anio = request.form.get("anio")
        modo = request.form.get("modo_carga")

        if not file or not anio:
            flash("Falta archivo o año", "danger")
            return redirect(url_for('subir_csv_abortos'))

        anio = int(anio)

        try:
            # ============================
            # 📖 Leer CSV
            # ============================
            df = pd.read_csv(file, dtype=str)

            # Normalizar columnas
            df.columns = [
                col.strip().lower()
                .replace(" ", "_")
                .replace("ó", "o")
                for col in df.columns
            ]

            # ============================
            # 🧹 Limpieza
            # ============================
            df["anio"] = anio

            # Limpiar números
            for col in ["lui", "ameu", "medicamento", "no_especificado", "total"]:
                if col in df.columns:
                    df[col] = df[col].str.replace(",", "").fillna("0")

            # Limpiar claves
            if "clues" in df.columns:
                df["clues"] = df["clues"].str.upper().str.strip()

            # ============================
            # 🏥 Filtrar por catálogo
            # ============================
            conn = mysql.connection
            cursor = conn.cursor()

            cursor.execute("SELECT clues FROM catalogo_unidades")
            claves_validas = set(row[0].upper().strip() for row in cursor.fetchall())

            df = df[df["clues"].isin(claves_validas)].copy()

            # ============================
            # 🔓 DB
            # ============================
            cursor.execute("SET FOREIGN_KEY_CHECKS = 0")

            if modo in ["actualizar", "reemplazar"]:
                cursor.execute("DELETE FROM abortos WHERE anio = %s", (anio,))

            # ============================
            # 🚀 Insertar en bloques
            # ============================
            columnas_db = [
                "anio", "jurisdiccion", "municipio", "clues", "mes",
                "lui", "ameu", "medicamento", "no_especificado", "total"
            ]

            # Asegurar columnas
            for col in columnas_db:
                if col not in df.columns:
                    df[col] = None

            df_final = df[columnas_db]

            valores = [tuple(x) for x in df_final.to_numpy()]

            sql = f"""
                INSERT INTO abortos ({', '.join(columnas_db)})
                VALUES ({', '.join(['%s'] * len(columnas_db))})
            """

            bloque = 10000
            for i in range(0, len(valores), bloque):
                cursor.executemany(sql, valores[i:i + bloque])

            conn.commit()

            flash(f"Abortos {anio} cargado correctamente", "success")

        except Exception as e:
            conn.rollback()
            flash(f"Error: {str(e)}", "danger")
            print(f"❌ Error abortos: {e}")

        finally:
            cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
            cursor.close()

        return redirect(url_for('admin.subir_csv_abortos'))

    return render_template('admin/subir_csv_abortos.html')



@admin.route('/upload_afecciones_morbi', methods=['GET', 'POST'])
@login_required
def subir_csv_afecciones_morbi():
    if request.method == 'POST':

        file = request.files.get("file")
        anio = request.form.get("anio")
        modo = request.form.get("modo_carga")

        if not file or not anio:
            flash("Falta archivo o año", "danger")
            return redirect(url_for('subir_csv_afecciones_morbi'))

        anio = int(anio)

        try:
            # ============================
            # 📖 Leer CSV
            # ============================
            df = pd.read_csv(file, dtype=str)

            # Normalizar columnas
            df.columns = [
                col.strip().lower()
                .replace(" ", "_")
                .replace("ó", "o")
                for col in df.columns
            ]

            # ============================
            # 🧹 Limpieza
            # ============================
            df["anio"] = anio

            # Limpiar total
            if "total" in df.columns:
                df["total"] = (
                    df["total"]
                    .str.replace(",", "", regex=False)
                    .fillna("0")
                    .astype(int)
                )

            # Limpiar grupo
            if "grupo" in df.columns:
                df["grupo"] = df["grupo"].str.strip()

            # Limpiar claves
            if "clues" in df.columns:
                df["clues"] = df["clues"].str.upper().str.strip()

            # ============================
            # 🏥 Filtrar por catálogo
            # ============================
            conn = mysql.connection
            cursor = conn.cursor()

            cursor.execute("SELECT clues FROM catalogo_unidades")
            claves_validas = set(row[0].upper().strip() for row in cursor.fetchall())

            df = df[df["clues"].isin(claves_validas)].copy()

            # ============================
            # 🔓 DB
            # ============================
            cursor.execute("SET FOREIGN_KEY_CHECKS = 0")

            if modo in ["actualizar", "reemplazar"]:
                cursor.execute("DELETE FROM afecciones_morbi WHERE anio = %s", (anio,))

            # ============================
            # 🚀 Insertar en bloques
            # ============================
            columnas_db = [
                "anio", "jurisdiccion", "municipio", "clues", "mes","especialidad",
                "grupo", "total"
            ]

            # Asegurar columnas
            for col in columnas_db:
                if col not in df.columns:
                    df[col] = None

            df_final = df[columnas_db]

            valores = [tuple(x) for x in df_final.to_numpy()]

            sql = f"""
                INSERT INTO afecciones_morbi ({', '.join(columnas_db)})
                VALUES ({', '.join(['%s'] * len(columnas_db))})
            """

            bloque = 10000
            for i in range(0, len(valores), bloque):
                cursor.executemany(sql, valores[i:i + bloque])

            conn.commit()

            flash(f"Afecciones {anio} cargado correctamente", "success")

        except Exception as e:
            conn.rollback()
            flash(f"Error: {str(e)}", "danger")
            print(f"❌ Error afecciones: {e}")

        finally:
            cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
            cursor.close()

        return redirect(url_for('admin.subir_csv_afecciones_morbi'))

    return render_template('admin/subir_csv_afecciones_morbi.html')



@admin.route('/upload_afecciones_morta', methods=['GET', 'POST'])
@login_required
def subir_csv_afecciones_morta():
    if request.method == 'POST':

        file = request.files.get("file")
        anio = request.form.get("anio")
        modo = request.form.get("modo_carga")

        if not file or not anio:
            flash("Falta archivo o año", "danger")
            return redirect(url_for('admin.subir_csv_afecciones_morta'))

        anio = int(anio)

        try:
            # ============================
            # 📖 Leer CSV
            # ============================
            df = pd.read_csv(file, dtype=str)

            # Normalizar columnas
            df.columns = [
                col.strip().lower()
                .replace(" ", "_")
                .replace("ó", "o")
                for col in df.columns
            ]

            # ============================
            # 🧹 Limpieza
            # ============================
            df["anio"] = anio

            # Limpiar total
            if "total" in df.columns:
                df["total"] = (
                    df["total"]
                    .str.replace(",", "", regex=False)
                    .fillna("0")
                    .astype(int)
                )

            # Limpiar grupo
            if "grupo" in df.columns:
                df["grupo"] = df["grupo"].str.strip()

            # Limpiar claves
            if "clues" in df.columns:
                df["clues"] = df["clues"].str.upper().str.strip()

            # ============================
            # 🏥 Filtrar por catálogo
            # ============================
            conn = mysql.connection
            cursor = conn.cursor()

            cursor.execute("SELECT clues FROM catalogo_unidades")
            claves_validas = set(row[0].upper().strip() for row in cursor.fetchall())

            df = df[df["clues"].isin(claves_validas)].copy()

            # ============================
            # 🔓 DB
            # ============================
            cursor.execute("SET FOREIGN_KEY_CHECKS = 0")

            if modo in ["actualizar", "reemplazar"]:
                cursor.execute("DELETE FROM afecciones_morta WHERE anio = %s", (anio,))

            # ============================
            # 🚀 Insertar en bloques
            # ============================
            columnas_db = [
                "anio", "jurisdiccion", "municipio", "clues", "mes","especialidad",
                "grupo", "total"
            ]

            # Asegurar columnas
            for col in columnas_db:
                if col not in df.columns:
                    df[col] = None

            df_final = df[columnas_db]

            valores = [tuple(x) for x in df_final.to_numpy()]

            sql = f"""
                INSERT INTO afecciones_morta ({', '.join(columnas_db)})
                VALUES ({', '.join(['%s'] * len(columnas_db))})
            """

            bloque = 10000
            for i in range(0, len(valores), bloque):
                cursor.executemany(sql, valores[i:i + bloque])

            conn.commit()

            flash(f"Afecciones {anio} cargado correctamente", "success")

        except Exception as e:
            conn.rollback()
            flash(f"Error: {str(e)}", "danger")
            print(f"❌ Error afecciones: {e}")

        finally:
            cursor.execute("SET FOREIGN_KEY_CHECKS = 1")
            cursor.close()

        return redirect(url_for('admin.subir_csv_afecciones_morta'))

    return render_template('admin/subir_csv_afecciones_morta.html')