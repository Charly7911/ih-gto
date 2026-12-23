# app/routes/main.py
import MySQLdb
from flask import Blueprint, current_app, flash, render_template, redirect, session, url_for
from flask_login import login_required, login_user, current_user, logout_user
from app import mysql
from app.models import User
from app.routes.forms import LoginForm
from app.utils.auditoria import registrar_auditoria

main = Blueprint('main', __name__)


# -----------------------------
# LOGIN SOLO PARA ADMIN
# -----------------------------
@main.route('/login', methods=['GET', 'POST'])
def login():
    if current_user.is_authenticated:
        return redirect(url_for('bienvenida.inicio'))

    form = LoginForm()

    if form.validate_on_submit():
        username = form.username.data.strip()
        password = form.password.data.strip()

        cursor = mysql.connection.cursor(MySQLdb.cursors.DictCursor)

        try:
            cursor.execute(
                'SELECT * FROM user WHERE username = %s', (username,)
            )
            user_data = cursor.fetchone()

            if not user_data:
                registrar_auditoria(
                    'LOGIN_FALLIDO',
                    username=username,
                    detalle={'motivo': 'usuario_no_existe'}
                )
                flash('Usuario o contraseña incorrectos.', 'danger')
                return render_template(
                    'bienvenida/bienvenida.html', form=form, mostrar_login=True
                )

            user = User(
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
                nombre_oculto=user_data.get('nombre_oculto', ''),
            )

            if not user.check_password(password):
                registrar_auditoria(
                    'LOGIN_FALLIDO',
                    user_id=user.id,
                    username=user.username,
                    rol_id=user.rol_id,
                    detalle={'motivo': 'password_incorrecto'}
                )
                flash('Usuario o contraseña incorrectos.', 'danger')
                return render_template(
                    'bienvenida/bienvenida.html', form=form, mostrar_login=True
                )

            if not getattr(user, 'activo', True):
                registrar_auditoria(
                    'LOGIN_FALLIDO',
                    user_id=user.id,
                    username=user.username,
                    rol_id=user.rol_id,
                    detalle={'motivo': 'usuario_inactivo'}
                )
                flash('Tu usuario está desactivado. Contacta al administrador.', 'warning')
                return render_template(
                    'bienvenida/bienvenida.html', form=form, mostrar_login=True
                )

            # Iniciar sesión correctamente
            login_user(user, remember=False)
            session.permanent = False
            session['user_id'] = user.id
            session['user_rol'] = user.rol_id
            session['nombre_usuario'] = user.nombre

            registrar_auditoria(
                'LOGIN',
                user_id=user.id,
                username=user.username,
                rol_id=user.rol_id,
                detalle={'metodo': 'password'}
            )

            current_app.logger.info(
                f'LOGIN EXITOSO: {current_user.username} (ID: {current_user.id})'
            )

            return redirect(url_for('bienvenida.inicio'))

        except Exception as e:
            current_app.logger.error(f'Error en login: {e}')
            flash('Error interno del servidor. Intente más tarde.', 'danger')

        finally:
            cursor.close()

    return render_template(
        'bienvenida/bienvenida.html', form=form, mostrar_login=True
    )


@main.route('/logout')
@login_required
def logout():
    registrar_auditoria(
        'LOGOUT',
        user_id=getattr(current_user, 'id', None),
        username=getattr(current_user, 'username', None),
        rol_id=getattr(current_user, 'rol_id', None)
    )
    logout_user()
    session.clear()

    flash("Sesión cerrada correctamente.", "success")
    return redirect(url_for('bienvenida.inicio'))


@main.route('/acceso-admin')
def acceso_admin():
    return render_template('login.html', form=LoginForm())




