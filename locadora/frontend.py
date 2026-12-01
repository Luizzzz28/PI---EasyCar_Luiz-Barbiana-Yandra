import re
import unicodedata
from decimal import Decimal
from types import SimpleNamespace

from django import forms
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.auth.password_validation import validate_password
from django.contrib.auth.models import Group
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, Sum
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify
from PIL import Image

from dashboard_locadora.core.catalogo import CARROS_DISPONIVEIS, PERCENTUAL
from . import services
from .models import Aluguel, Carro, Multa, PerfilCliente
from .permissions import GRUPO_CLIENTES, eh_funcionario

TOLERANCIA_HORAS = Decimal('1')
LIMITE_FAIXA_HORA = Decimal('3')
PERCENTUAL_MULTA = PERCENTUAL
FAIXAS_ATRASO = (
    {'faixa': 'Até 1 hora', 'regra': 'Tolerância - sem cobrança'},
    {'faixa': 'De 1h até 3h', 'regra': '10% da diária por hora de atraso'},
    {'faixa': 'Acima de 3h', 'regra': '1 diária + 10%, por dia (ou fração) de atraso'},
)

User = get_user_model()


def _somente_digitos(valor):
    return re.sub(r'\D', '', valor or '')


def _normalizar_busca(valor):
    return ''.join(
        caractere
        for caractere in unicodedata.normalize('NFD', valor.casefold())
        if unicodedata.category(caractere) != 'Mn'
    )


def _carro_para_tela(carro, dados_catalogo=None):
    diaria = carro.diaria if carro else None
    if diaria is None and dados_catalogo:
        diaria = dados_catalogo['diaria']

    credito_catalogo = dados_catalogo['credito'] if dados_catalogo else None
    status = carro.get_status_display() if carro else 'Modelo demonstrativo'
    if carro and carro.eh_demonstracao:
        status = f'{status} · demonstração'

    if carro and carro.eh_demonstracao:
        diaria_label = 'Diária de demonstração'
    elif carro and carro.diaria is not None:
        diaria_label = 'Diária cadastrada'
    elif dados_catalogo:
        diaria_label = 'Diária de referência'
    else:
        diaria_label = 'Diária'

    return SimpleNamespace(
        id=carro.pk if carro else None,
        slug=str(carro.pk) if carro else dados_catalogo['slug'],
        nome=carro.modelo if carro else dados_catalogo['nome'],
        ano=carro.ano if carro else None,
        placa=carro.placa if carro else '',
        categoria=dados_catalogo['categoria'] if dados_catalogo else '',
        status=status,
        diaria=diaria,
        diaria_label=diaria_label,
        taxa_hora=diaria * PERCENTUAL_MULTA if diaria is not None else None,
        multa_dia=diaria * (1 + PERCENTUAL_MULTA) if diaria is not None else None,
        imagem=dados_catalogo['imagem'] if dados_catalogo else 'core/img/car-photo-fleet.jpg',
        foto_url=reverse('foto-carro', args=[carro.pk]) if carro and carro.foto else '',
        credito=SimpleNamespace(
            description_url=credito_catalogo['description_url'] if credito_catalogo else '',
            autor=(
                credito_catalogo.get('autor') or credito_catalogo.get('artist')
                if credito_catalogo
                else 'Imagem ilustrativa'
            ),
            license=credito_catalogo['license'] if credito_catalogo else '',
            license_url=credito_catalogo['license_url'] if credito_catalogo else '',
        ),
        eh_catalogo=dados_catalogo is not None,
        eh_frota=carro is not None,
        eh_demonstracao=carro.eh_demonstracao if carro else False,
        alugavel=carro is not None and carro.status == Carro.Status.DISPONIVEL,
    )


def _carros_para_tela():
    catalogo_por_nome = {
        slugify(item['nome']): item
        for item in CARROS_DISPONIVEIS
    }
    carros_cadastrados = list(Carro.objects.order_by('modelo', 'placa'))
    modelos_reais = {
        slugify(carro.modelo)
        for carro in carros_cadastrados
        if not carro.eh_demonstracao
    }
    carros = []
    modelos_com_unidade = set()

    for carro in carros_cadastrados:
        modelo = slugify(carro.modelo)
        if carro.eh_demonstracao and modelo in modelos_reais:
            continue
        dados_catalogo = catalogo_por_nome.get(modelo)
        if dados_catalogo:
            modelos_com_unidade.add(modelo)
        carros.append(_carro_para_tela(carro, dados_catalogo))

    carros.extend(
        _carro_para_tela(None, dados_catalogo)
        for modelo, dados_catalogo in catalogo_por_nome.items()
        if modelo not in modelos_com_unidade
    )
    veiculos_reais = sum(not carro.eh_demonstracao for carro in carros if carro.eh_frota)
    unidades_demo = sum(carro.eh_demonstracao for carro in carros)
    return carros, veiculos_reais, unidades_demo


class ClienteCadastroForm(forms.Form):
    nome = forms.CharField(label='Nome completo', max_length=150)
    username = forms.CharField(label='Usuário', max_length=150)
    password = forms.CharField(label='Senha', widget=forms.PasswordInput)
    cnh = forms.CharField(label='CNH', max_length=20)
    telefone = forms.CharField(label='Telefone', max_length=20)
    endereco = forms.CharField(label='Endereço', max_length=255)

    def clean_username(self):
        username = self.cleaned_data['username'].strip()
        if User.objects.filter(username__iexact=username).exists():
            raise forms.ValidationError('Este nome de usuário já está em uso.')
        return username

    def clean_password(self):
        password = self.cleaned_data['password']
        validate_password(password)
        return password

    def clean_cnh(self):
        cnh = _somente_digitos(self.cleaned_data['cnh'])
        if len(cnh) != 11:
            raise forms.ValidationError('A CNH deve ter 11 dígitos.')
        if PerfilCliente.objects.filter(cnh=cnh).exists():
            raise forms.ValidationError('Já existe um cliente com esta CNH.')
        return cnh

    def clean_telefone(self):
        telefone = _somente_digitos(self.cleaned_data['telefone'])
        if len(telefone) not in (10, 11):
            raise forms.ValidationError('Informe DDD e telefone com 10 ou 11 dígitos.')
        return telefone


class CarroCadastroForm(forms.ModelForm):
    placa = forms.CharField(label='Placa', max_length=10)

    class Meta:
        model = Carro
        fields = ['modelo', 'placa', 'chassi', 'ano', 'foto', 'diaria']
        widgets = {
            'diaria': forms.NumberInput(attrs={'min': '0.01', 'step': '0.01'}),
            'foto': forms.ClearableFileInput(attrs={'accept': 'image/jpeg,image/png,image/webp'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['chassi'].required = True
        self.fields['foto'].help_text = 'JPEG, PNG ou WEBP; máximo de 5 MB.'

    def clean_placa(self):
        placa = re.sub(r'[\s-]', '', self.cleaned_data['placa']).upper()
        if not re.fullmatch(r'[A-Z]{3}[0-9][A-Z0-9][0-9]{2}', placa):
            raise forms.ValidationError('Placa inválida. Use ABC1234 ou ABC1D23.')
        if Carro.objects.filter(placa=placa).exists():
            raise forms.ValidationError('Já existe um carro com esta placa.')
        return placa

    def clean_chassi(self):
        chassi = re.sub(r'\s', '', self.cleaned_data['chassi']).upper()
        if not re.fullmatch(r'[A-HJ-NPR-Z0-9]{17}', chassi):
            raise forms.ValidationError('O chassi deve ter 17 caracteres e não pode conter I, O ou Q.')
        if Carro.objects.filter(chassi=chassi).exists():
            raise forms.ValidationError('Já existe um carro com este chassi.')
        return chassi

    def clean_foto(self):
        foto = self.cleaned_data.get('foto')
        if foto is None:
            return foto
        if foto.size > 5 * 1024 * 1024:
            raise forms.ValidationError('A foto deve ter no máximo 5 MB.')
        if foto.image.format not in {'JPEG', 'PNG', 'WEBP'}:
            raise forms.ValidationError('Envie uma imagem JPEG, PNG ou WEBP.')
        return foto


class AluguelCadastroForm(forms.Form):
    perfil_cliente = forms.ModelChoiceField(
        label='Cliente',
        queryset=PerfilCliente.objects.none(),
        empty_label='Selecione um cliente',
    )
    carro = forms.ModelChoiceField(
        label='Carro',
        queryset=Carro.objects.none(),
        empty_label='Selecione um carro disponível',
    )
    data_inicio = forms.DateField(label='Data de início', widget=forms.DateInput(attrs={'type': 'date'}))
    data_fim = forms.DateField(label='Data prevista de devolução', widget=forms.DateInput(attrs={'type': 'date'}))
    valor = forms.DecimalField(
        label='Valor total do aluguel',
        max_digits=10,
        decimal_places=2,
        min_value=Decimal('0.01'),
        required=False,
    )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields['carro'].label_from_instance = lambda carro: carro.modelo
        self.fields['perfil_cliente'].queryset = PerfilCliente.objects.select_related('user').order_by(
            'user__first_name', 'user__username'
        )
        self.fields['carro'].queryset = Carro.objects.filter(
            status=Carro.Status.DISPONIVEL
        ).order_by('modelo', 'placa')

    def clean(self):
        dados = super().clean()
        inicio = dados.get('data_inicio')
        fim = dados.get('data_fim')
        carro = dados.get('carro')
        if inicio and fim and fim < inicio:
            self.add_error('data_fim', 'A devolução prevista não pode ser anterior ao início.')
        elif inicio and fim and carro and carro.diaria is not None:
            diarias = max(1, (fim - inicio).days)
            valor_calculado = carro.diaria * diarias
            if valor_calculado > Decimal('99999999.99'):
                self.add_error('valor', 'O valor total ultrapassa o limite permitido.')
            else:
                dados['valor'] = valor_calculado
        elif dados.get('valor') is None:
            self.add_error('valor', 'Informe o valor total para este veículo.')
        return dados


class MultaAtrasoForm(forms.Form):
    aluguel = forms.ModelChoiceField(
        label='Aluguel atrasado',
        queryset=Aluguel.objects.none(),
        empty_label='Selecione um aluguel',
    )
    dias_atrasos = forms.IntegerField(label='Dias de atraso', min_value=1)
    valor = forms.DecimalField(
        label='Valor da multa',
        max_digits=10,
        decimal_places=2,
        min_value=Decimal('0.01'),
    )
    data_infracao = forms.DateField(
        label='Data da infração',
        initial=timezone.localdate,
        widget=forms.DateInput(attrs={'type': 'date'}),
    )
    motivo = forms.CharField(
        label='Motivo',
        max_length=500,
        initial='Atraso na devolução do veículo',
        widget=forms.Textarea(attrs={'rows': 3}),
    )

    def __init__(self, perfil_cliente, *args, **kwargs):
        super().__init__(*args, **kwargs)
        alugueis_atrasados = Aluguel.objects.filter(
            perfil_cliente=perfil_cliente,
            status=Aluguel.Status.ATIVO,
            data_fim__lt=timezone.localdate(),
        ).select_related('carro')
        self.fields['aluguel'].queryset = alugueis_atrasados
        self.fields['aluguel'].label_from_instance = (
            lambda aluguel: f'{aluguel.carro.modelo} — devolução prevista em '
            f'{aluguel.data_fim.strftime("%d/%m/%Y")}'
        )


def _exigir_funcionario(request):
    if not eh_funcionario(request.user):
        raise PermissionDenied


@login_required(login_url='/api-auth/login/')
def dashboard(request):
    _exigir_funcionario(request)
    filtro = request.GET.get('modelo', '').strip()
    alugueis = Aluguel.objects.select_related('carro', 'perfil_cliente__user', 'funcionario').prefetch_related(
        'multas'
    )
    if filtro:
        alugueis = alugueis.filter(carro__modelo=filtro)
    alugueis = list(alugueis)
    carros = list(Carro.objects.order_by('modelo', 'placa'))
    receita = sum((aluguel.valor for aluguel in alugueis), Decimal('0'))
    multas_por_aluguel = {
        item['aluguel_id']: item['total']
        for item in Multa.objects.filter(aluguel__in=alugueis)
        .values('aluguel_id')
        .annotate(total=Sum('valor'))
    }
    multas = sum(multas_por_aluguel.values(), Decimal('0'))
    hoje = timezone.localdate()
    for aluguel in alugueis:
        aluguel.multa_total = multas_por_aluguel.get(aluguel.pk, Decimal('0'))
        aluguel.atrasado = aluguel.status == Aluguel.Status.ATIVO and aluguel.data_fim < hoje
    atrasados = sum(
        aluguel.status == Aluguel.Status.ATIVO and aluguel.data_fim < hoje
        for aluguel in alugueis
    )
    por_categoria = []
    grupos_modelo = sorted({
        (aluguel.carro.modelo, aluguel.carro.eh_demonstracao)
        for aluguel in alugueis
    })
    for modelo, eh_demonstracao in grupos_modelo:
        valor = sum(
            (
                aluguel.valor
                for aluguel in alugueis
                if aluguel.carro.modelo == modelo
                and aluguel.carro.eh_demonstracao == eh_demonstracao
            ),
            Decimal('0'),
        )
        nome = f'{modelo} (demonstração)' if eh_demonstracao else modelo
        por_categoria.append({'nome': nome, 'valor': valor})
    maximo = max((item['valor'] for item in por_categoria), default=Decimal('0')) or Decimal('1')
    for item in por_categoria:
        item['pct'] = int(item['valor'] / maximo * 100)
    diarios = {}
    tarifas_por_modelo = {}
    for carro in sorted(carros, key=lambda item: item.eh_demonstracao):
        if carro.diaria is not None:
            diarios.setdefault(carro.modelo, float(carro.diaria))
            tarifas_por_modelo.setdefault(carro.modelo, carro)
    modelos_reais = {
        slugify(carro.modelo)
        for carro in carros
        if not carro.eh_demonstracao
    }
    carros_demo_count = sum(
        carro.eh_demonstracao and slugify(carro.modelo) not in modelos_reais
        for carro in carros
    )
    return render(request, 'core/dashboard.html', {
        'alugueis': alugueis,
        'categorias': [
            SimpleNamespace(
                nome=modelo,
                diaria=carro.diaria,
                taxa_hora=carro.diaria * PERCENTUAL_MULTA,
                multa_dia=carro.diaria * (1 + PERCENTUAL_MULTA),
            )
            for modelo, carro in sorted(tarifas_por_modelo.items())
        ],
        'filtro': filtro,
        'receita': receita,
        'multas': multas,
        'total': receita + multas,
        'qtd': len(alugueis),
        'atrasados': atrasados,
        'por_categoria': por_categoria,
        'diarias_json': diarios,
        'faixas_atraso': FAIXAS_ATRASO,
        'carros_count': sum(not carro.eh_demonstracao for carro in carros),
        'carros_demo_count': carros_demo_count,
    })


def carros_disponiveis(request):
    carros, veiculos_reais, unidades_demo = _carros_para_tela()
    busca = request.GET.get('q', '').strip()
    if busca:
        termo = _normalizar_busca(busca)
        carros = [carro for carro in carros if termo in _normalizar_busca(carro.nome)]
    return render(request, 'core/carros.html', {
        'carros': carros,
        'busca': busca,
        'quantidade_resultados': len(carros),
        'quantidade_modelos': len(CARROS_DISPONIVEIS),
        'veiculos_reais': veiculos_reais,
        'unidades_demo': unidades_demo,
        'is_funcionario': eh_funcionario(request.user),
    })


def foto_carro(request, carro_id):
    carro = get_object_or_404(Carro, pk=carro_id)
    if not carro.foto:
        raise Http404('Este veículo não possui foto.')
    with carro.foto.open('rb') as arquivo:
        with Image.open(arquivo) as imagem:
            content_type = Image.MIME.get(imagem.format)
    if content_type not in {'image/jpeg', 'image/png', 'image/webp'}:
        raise Http404('O formato da foto não é compatível.')
    return FileResponse(carro.foto.open('rb'), content_type=content_type)


@login_required(login_url='/api-auth/login/')
def novo_carro(request):
    _exigir_funcionario(request)
    form = CarroCadastroForm(request.POST or None, request.FILES or None)
    if request.method == 'POST' and form.is_valid():
        carro = form.save(commit=False)
        carro.status = Carro.Status.DISPONIVEL
        carro.save()
        messages.success(request, f'{carro.modelo} cadastrado com sucesso.')
        return redirect('carros-disponiveis')
    return render(request, 'core/novo_carro.html', {'form': form})


@login_required(login_url='/api-auth/login/')
def novo_aluguel(request):
    _exigir_funcionario(request)
    carro_id = request.GET.get('carro')
    initial = {}
    if carro_id:
        initial['carro'] = carro_id
    form = AluguelCadastroForm(request.POST or None, initial=initial)
    catalogo_por_modelo = {
        slugify(item['nome']): item
        for item in CARROS_DISPONIVEIS
    }
    carros_disponiveis = [
        _carro_para_tela(carro, catalogo_por_modelo.get(slugify(carro.modelo)))
        for carro in form.fields['carro'].queryset
    ]
    if request.method == 'POST' and form.is_valid():
        try:
            aluguel = services.registrar_aluguel(form.cleaned_data, request.user)
        except services.RegraDeNegocio as erro:
            form.add_error('carro', str(erro))
        else:
            messages.success(request, f'Aluguel #{aluguel.pk} registrado com sucesso.')
            return redirect('dashboard')
    carro_selecionado = None
    if form['carro'].value():
        carro_selecionado = next(
            (carro for carro in carros_disponiveis if str(carro.id) == str(form['carro'].value())),
            None,
        )
    return render(request, 'core/novo_aluguel.html', {
        'form': form,
        'carro_selecionado': carro_selecionado,
        'carros_disponiveis': carros_disponiveis,
        'tem_clientes': PerfilCliente.objects.exists(),
    })


def taxas_atraso(request):
    carros, _, _ = _carros_para_tela()
    carros = [carro for carro in carros if carro.diaria is not None]
    return render(request, 'core/taxas_atraso.html', {
        'faixas_atraso': FAIXAS_ATRASO,
        'carros': carros,
        'catalogo_calculadora': [
            {'slug': carro.slug, 'diaria': float(carro.diaria)}
            for carro in carros
        ],
        'parametros_calculadora': {
            'tolerancia_horas': float(TOLERANCIA_HORAS),
            'limite_faixa_hora': float(LIMITE_FAIXA_HORA),
            'percentual': float(PERCENTUAL_MULTA),
        },
    })


@login_required(login_url='/api-auth/login/')
def clientes(request):
    _exigir_funcionario(request)
    form = ClienteCadastroForm(request.POST or None)
    if request.method == 'POST' and form.is_valid():
        nome = form.cleaned_data['nome'].strip()
        partes = nome.split(maxsplit=1)
        with transaction.atomic():
            user = User.objects.create_user(
                username=form.cleaned_data['username'],
                password=form.cleaned_data['password'],
                first_name=partes[0],
                last_name=partes[1] if len(partes) > 1 else '',
            )
            grupo, _ = Group.objects.get_or_create(name=GRUPO_CLIENTES)
            user.groups.add(grupo)
            PerfilCliente.objects.create(
                user=user,
                cnh=form.cleaned_data['cnh'],
                telefone=form.cleaned_data['telefone'],
                endereco=form.cleaned_data['endereco'],
            )
        messages.success(request, 'Cliente cadastrado com sucesso.')
        return redirect('clientes')

    busca = request.GET.get('q', '').strip()
    lista_clientes = PerfilCliente.objects.select_related('user').order_by(
        'user__first_name', 'user__last_name', 'user__username'
    )
    if busca:
        digitos = _somente_digitos(busca)
        consulta = (
            Q(user__first_name__icontains=busca)
            | Q(user__last_name__icontains=busca)
            | Q(user__username__icontains=busca)
        )
        if digitos:
            consulta |= Q(cnh__icontains=digitos)
        lista_clientes = lista_clientes.filter(consulta)
    perfis_clientes = list(lista_clientes)
    alugueis_atrasados = set(
        Aluguel.objects.filter(
            perfil_cliente__in=perfis_clientes,
            status=Aluguel.Status.ATIVO,
            data_fim__lt=timezone.localdate(),
        ).values_list('perfil_cliente_id', flat=True)
    )
    clientes_tela = [
        SimpleNamespace(
            id=perfil.pk,
            nome=perfil.user.get_full_name() or perfil.user.username,
            telefone=perfil.telefone,
            criado_em=perfil.user.date_joined,
            tem_aluguel_atrasado=perfil.pk in alugueis_atrasados,
        )
        for perfil in perfis_clientes
    ]
    return render(request, 'core/clientes.html', {
        'form': form,
        'clientes': clientes_tela,
        'busca': busca,
    })


@login_required(login_url='/api-auth/login/')
def multa_atraso(request, perfil_cliente_id):
    _exigir_funcionario(request)
    perfil_cliente = get_object_or_404(
        PerfilCliente.objects.select_related('user'),
        pk=perfil_cliente_id,
    )
    form = MultaAtrasoForm(perfil_cliente, request.POST or None)
    tem_alugueis_atrasados = form.fields['aluguel'].queryset.exists()

    if request.method == 'POST' and form.is_valid():
        try:
            multa = services.registrar_multa(
                form.cleaned_data['aluguel'],
                request.user,
                valor=form.cleaned_data['valor'],
                dias_atrasos=form.cleaned_data['dias_atrasos'],
                motivo=form.cleaned_data['motivo'],
                data_infracao=form.cleaned_data['data_infracao'],
            )
        except services.RegraDeNegocio as erro:
            form.add_error('aluguel', str(erro))
        else:
            messages.success(request, f'Multa #{multa.pk} registrada para {perfil_cliente}.')
            return redirect('clientes')

    return render(request, 'core/nova_multa.html', {
        'form': form,
        'perfil_cliente': perfil_cliente,
        'tem_alugueis_atrasados': tem_alugueis_atrasados,
    })
