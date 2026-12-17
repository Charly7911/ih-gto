from datetime import date, datetime
from flask import Blueprint, render_template
from flask_login import current_user
from app.models import get_db_connection
from app.routes.forms import LoginForm


bienvenida_bp = Blueprint('bienvenida', __name__)


def _normalizar_control_anual(rows):
    """Convierte filas de cursor (dict o tupla) a lista serializable."""
    resultado = []
    if not rows:
        return resultado

    for row in rows:
        if isinstance(row, dict):
            anio = row.get("anio")
            estatus_inicio = row.get("estatus_inicio")
            fecha_act = row.get("fecha_actualizacion")
            estatus = row.get("estatus")
        else:
            anio = row[0] if len(row) > 0 else None
            estatus_inicio = row[1] if len(row) > 1 else None
            fecha_act = row[2] if len(row) > 2 else None
            estatus = row[3] if len(row) > 3 else None

        if isinstance(fecha_act, (date, datetime)):
            fecha_act = fecha_act.isoformat()

        resultado.append({
            "anio": anio,
            "estatus_inicio": estatus_inicio,
            "fecha_actualizacion": fecha_act,
            "estatus": estatus,
        })

    return resultado


@bienvenida_bp.route('/')
def inicio():
    form = LoginForm()
    print("USUARIO ACTUAL:", current_user)
    print("ESTA AUTENTICADO:", current_user.is_authenticated)

    control_anual_seul = []
    control_anual_sis = []

    try:
        conn = get_db_connection()
        with conn.cursor() as cursor:
            # 🔹 Control anual SEUL (Egresos / Urgencias)
            cursor.execute("""
                SELECT anio, estatus_inicio, fecha_actualizacion, estatus
                FROM seul_control_anual
                ORDER BY anio
            """)
            control_anual_seul = _normalizar_control_anual(cursor.fetchall())

            # 🔹 Control anual SIS
            cursor.execute("""
                SELECT anio, estatus_inicio, fecha_actualizacion, estatus
                FROM sis_control_anual
                ORDER BY anio
            """)
            control_anual_sis = _normalizar_control_anual(cursor.fetchall())
    except Exception as e:
        print("Error al consultar control anual en bienvenida:", e)

    return render_template(
        'bienvenida/bienvenida.html',
        form=form,
        mostrar_login=not current_user.is_authenticated,
        control_anual_seul=control_anual_seul,
        control_anual_sis=control_anual_sis,
    )