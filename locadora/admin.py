#Arquivo admin.py para registrar os modelos no painel de administração do Django

import calendar
import csv
from datetime import timedelta
from decimal import Decimal

from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Sum
from django.http import HttpResponse
from django.urls import path
from django.utils import timezone

from .models import Aluguel, Carro, PerfilCliente, Multa
from .permissions import GRUPO_CLIENTES, GRUPO_FUNCIONARIOS

# User, Group e Token já são registrados pelo Django e pelo DRF (rest_framework.authtoken)
admin.site.site_header = 'Enterprise Aluguel de carros'
admin.site.site_title = 'Enterprise Aluguel de carros | Administração'
admin.site.index_title = 'Gestão da locadora'


#Registrar modelo de PerfilCliente
@admin.register(PerfilCliente)
class PerfilClienteAdmin(admin.ModelAdmin):
    list_display = ['user', 'cnh', 'telefone']
    search_fields = ['user__username', 'user__first_name', 'cnh']

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'user':
            kwargs['queryset'] = db_field.related_model.objects.filter(groups__name=GRUPO_CLIENTES)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


#Registrar modelo de Carro
@admin.register(Carro)
class CarroAdmin(admin.ModelAdmin):
    list_display = ['placa', 'modelo', 'ano', 'diaria', 'status', 'eh_demonstracao']
    list_filter = ['status', 'eh_demonstracao']
    search_fields = ['placa', 'chassi', 'modelo']


#Registrar modelo de Aluguel
@admin.register(Aluguel)
class AluguelAdmin(admin.ModelAdmin):
    change_list_template = 'admin/locadora/aluguel/change_list.html'
    list_display = ['id', 'carro', 'perfil_cliente', 'funcionario', 'data_inicio', 'data_fim', 'valor', 'status']
    list_filter = ['status', 'funcionario']
    search_fields = ['carro__placa', 'perfil_cliente__user__username']

    def changelist_view(self, request, extra_context=None):
        response = super().changelist_view(request, extra_context=extra_context)
        if not hasattr(response, 'context_data'):
            return response

        today = timezone.localdate()
        week_start = today - timedelta(days=today.weekday())
        month_start = today.replace(day=1)
        response.context_data['weekly_report_summary'] = self._report_summary(
            request, week_start, week_start + timedelta(days=6)
        )
        response.context_data['monthly_report_summary'] = self._report_summary(
            request, month_start, today.replace(day=calendar.monthrange(today.year, today.month)[1])
        )
        return response

    def get_urls(self):
        urls = super().get_urls()
        report_urls = [
            path(
                'reports/weekly/',
                self.admin_site.admin_view(self.weekly_report),
                name='locadora_aluguel_report_weekly',
            ),
            path(
                'reports/monthly/',
                self.admin_site.admin_view(self.monthly_report),
                name='locadora_aluguel_report_monthly',
            ),
        ]
        return report_urls + urls

    def _report_summary(self, request, start, end):
        summary = (
            self.get_queryset(request)
            .filter(data_inicio__range=(start, end))
            .aggregate(quantidade=Count('pk'), total=Sum('valor'))
        )
        return {
            'inicio': start,
            'fim': end,
            'quantidade': summary['quantidade'],
            'total': summary['total'] or Decimal('0.00'),
        }

    def weekly_report(self, request):
        today = timezone.localdate()
        start = today - timedelta(days=today.weekday())
        end = start + timedelta(days=6)
        return self._report_response(request, 'Semanal', start, end)

    def monthly_report(self, request):
        today = timezone.localdate()
        start = today.replace(day=1)
        end = today.replace(day=calendar.monthrange(today.year, today.month)[1])
        return self._report_response(request, 'Mensal', start, end)

    def _report_response(self, request, period, start, end):
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied

        alugueis = list(
            self.get_queryset(request)
            .filter(data_inicio__range=(start, end))
            .select_related('carro', 'perfil_cliente__user', 'funcionario')
            .order_by('data_inicio', 'id')
        )
        total = sum((aluguel.valor for aluguel in alugueis), Decimal('0'))

        response = HttpResponse(content_type='text/csv; charset=utf-8')
        response['Content-Disposition'] = (
            f'attachment; filename="relatorio_alugueis_{period.lower()}_{start}_{end}.csv"'
        )
        response.write('\ufeff')
        writer = csv.writer(response, delimiter=';')
        writer.writerow(['Relatório de aluguéis', period])
        writer.writerow(['Período', start.strftime('%d/%m/%Y'), end.strftime('%d/%m/%Y')])
        writer.writerow(['Quantidade de aluguéis', len(alugueis)])
        writer.writerow(['Valor total (R$)', f'{total:.2f}'.replace('.', ',')])
        writer.writerow([])
        writer.writerow([
            'ID', 'Carro', 'Placa', 'Cliente', 'Funcionário', 'Data de início',
            'Data prevista de devolução', 'Data de devolução', 'Valor (R$)', 'Status',
        ])
        for aluguel in alugueis:
            writer.writerow([
                aluguel.pk,
                _safe_csv_text(aluguel.carro.modelo),
                _safe_csv_text(aluguel.carro.placa),
                _safe_csv_text(aluguel.perfil_cliente.user.get_full_name() or aluguel.perfil_cliente.user.username),
                _safe_csv_text(aluguel.funcionario.username),
                aluguel.data_inicio.strftime('%d/%m/%Y'),
                aluguel.data_fim.strftime('%d/%m/%Y'),
                aluguel.data_devolucao.strftime('%d/%m/%Y') if aluguel.data_devolucao else '',
                f'{aluguel.valor:.2f}'.replace('.', ','),
                aluguel.get_status_display(),
            ])
        return response

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'funcionario':
            kwargs['queryset'] = db_field.related_model.objects.filter(groups__name=GRUPO_FUNCIONARIOS)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)


def _safe_csv_text(value):
    text = str(value)
    if text.startswith(('=', '+', '-', '@', '\t', '\r')):
        return f"'{text}"
    return text


#Registrar modelo de Multa
@admin.register(Multa)
class MultaAdmin(admin.ModelAdmin):
    list_display = ['id', 'aluguel', 'funcionario', 'data_infracao', 'data_pagamento', 'motivo', 'status']
    list_filter = ['status', 'funcionario']
    search_fields = ['aluguel__carro__placa', 'aluguel__perfil_cliente__user__username']

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == 'funcionario':
            kwargs['queryset'] = db_field.related_model.objects.filter(groups__name=GRUPO_FUNCIONARIOS)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)