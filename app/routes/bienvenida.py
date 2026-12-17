from flask import Blueprint, render_template
from flask_login import current_user
from app.routes.forms import LoginForm
# Importa aquí la misma función o consulta que usas en Egresos / SIS
# Ejemplo:
from app.routes.egresos import obtener_control_anual_seul
from app.routes.sis import obtener_control_anual_sis

bienvenida_bp = Blueprint('bienvenida', __name__)


@bienvenida_bp.route('/')
def inicio():
    form = LoginForm()
    print("USUARIO ACTUAL:", current_user)
    print("ESTA AUTENTICADO:", current_user.is_authenticated)

    # Reutiliza aquí la misma lógica/consulta de Egresos y SIS
    control_anual_seul = obtener_control_anual_seul()
    control_anual_sis = obtener_control_anual_sis()
    # (o control_anual = ...)

    return render_template(
        'bienvenida/bienvenida.html',
        form=form,
        mostrar_login=not current_user.is_authenticated,
        control_anual_seul=control_anual_seul,
        control_anual_sis=control_anual_sis,
    )