from django.contrib import admin
from .models import Group, Guardian, CrismaCandidate, CandidateGuardian, Contact, Meeting, Attendance
from unfold.admin import ModelAdmin, TabularInline
from django.contrib import admin
from django.urls import path, reverse
from django.shortcuts import render, get_object_or_404
from django.utils.html import format_html
from django.db.models import Prefetch
from datetime import datetime

from .models import Group, Guardian, CrismaCandidate, CandidateGuardian, Contact, Meeting, Attendance


class ContactInline(TabularInline):
    model = Contact
    extra = 1
    fields = ("type", "value", "label")
    # filtragem automática por 'kind' é simples no save (ver abaixo)

class CandidateGuardianInline(TabularInline):
    model = CandidateGuardian
    extra = 1

@admin.register(CrismaCandidate)
class CrismaCandidateAdmin(ModelAdmin):
    list_display = ("nome", "group", "total_presencas")
    list_filter = ("group",)
    search_fields = ("nome", "group__nome")
    inlines = [ContactInline, CandidateGuardianInline]

    def get_form(self, request, obj=None, **kwargs):
        # Garante que só 'nome' é realmente obrigatório; demais ficam opcionais
        form = super().get_form(request, obj, **kwargs)
        form.base_fields["group"].required = True
        return form

    def total_presencas(self, obj):
        return obj.presencas.filter(presente=True).count()

    def save_formset(self, request, form, formset, change):
        # Força o 'kind' correto nos contatos inline do candidato
        instances = formset.save(commit=False)
        for inst in instances:
            if isinstance(inst, Contact):
                inst.kind = "candidate"
                inst.guardian = None
            inst.save()
        formset.save_m2m()

@admin.register(Guardian)
class GuardianAdmin(ModelAdmin):
    list_display = ("nome", "qtd_crismandos")
    search_fields = ("nome",)
    inlines = [ContactInline]

    def save_formset(self, request, form, formset, change):
        instances = formset.save(commit=False)
        for inst in instances:
            if isinstance(inst, Contact):
                inst.kind = "guardian"
                inst.candidate = None
            inst.save()
        formset.save_m2m()

    def qtd_crismandos(self, obj):
        return obj.candidatos_vinculos.count()

@admin.register(Meeting)
class MeetingAdmin(ModelAdmin):
    list_display = ("data", "tema", "presentes_total")
    date_hierarchy = "data"
    search_fields = ("tema",)

    def presentes_total(self, obj):
        tot = obj.presencas.count()
        pres = obj.presencas.filter(presente=True).count()
        return f"{pres}/{tot}"

@admin.register(Attendance)
class AttendanceAdmin(ModelAdmin):
    list_display = ("meeting", "candidate", "presente")
    list_filter = ("presente", "meeting__data", "candidate__group")
    search_fields = ("candidate__nome",)

@admin.register(Group)
class GroupAdmin(admin.ModelAdmin):
    list_display = ("nome", "patrono", "qtd_crismandos", "ver_matriz_link")
    search_fields = ("nome", "patrono")

    def qtd_crismandos(self, obj):
        return obj.crismandos.count()

    def ver_matriz_link(self, obj):
        url = reverse("admin:crisma_group_matrix", args=[obj.pk])
        return format_html('<a class="button" href="{}">Matriz de presenças</a>', url)
    ver_matriz_link.short_description = "Matriz"

    # ------- URL extra /admin/crisma/group/<id>/matrix/ ----------
    def get_urls(self):
        urls = super().get_urls()
        custom = [
            path(
                "<int:group_id>/matrix/",
                self.admin_site.admin_view(self.matrix_view),
                name="crisma_group_matrix",
            ),
        ]
        return custom + urls

    def matrix_view(self, request, group_id: int):
        """
        Página custom no Admin: matriz de presenças
        - Filtros simples por intervalo de datas (opcional)
        - Cores: P=verde, F=vermelho, FJ=amarelo
        - Contagens por aluno e coluna "Alerta"
        """
        group = get_object_or_404(Group, pk=group_id)

        # --- filtros por data (opcional) ---
        # use inputs <input type="date"> no template (YYYY-MM-DD)
        start_str = request.GET.get("start")  # '2025-02-01'
        end_str = request.GET.get("end")      # '2025-08-31'
        d_start = datetime.strptime(start_str, "%Y-%m-%d").date() if start_str else None
        d_end   = datetime.strptime(end_str,   "%Y-%m-%d").date() if end_str else None

        meetings_qs = Meeting.objects.all().order_by("data")
        if d_start:
            meetings_qs = meetings_qs.filter(data__gte=d_start)
        if d_end:
            meetings_qs = meetings_qs.filter(data__lte=d_end)
        dates = list(meetings_qs.values_list("data", flat=True))

        # crismandos da turma
        candidates = list(
            CrismaCandidate.objects.filter(group=group).order_by("nome").only("id", "nome")
        )

        # todas as presenças deste grupo dentro do range
        atts = Attendance.objects.filter(candidate__group=group, meeting__data__in=dates)\
                                 .select_related("candidate", "meeting")

        # mapa (candidate_id, date) -> "P"/"F"/"FJ"
        cell = {}
        for a in atts:
            if a.presente:
                mark = "P"
            else:
                mark = "FJ" if (a.justificativa or "").strip().upper().startswith("FJ") else "F"
            cell[(a.candidate_id, a.meeting.data)] = mark

        # linhas para o template
        rows = []
        for cand in candidates:
            marks = []
            cP = cF = cFJ = 0
            for d in dates:
                m = cell.get((cand.id, d), "")
                if m == "P": cP += 1
                elif m == "FJ": cFJ += 1
                elif m == "F": cF += 1
                marks.append(m)
            # regra de alerta (ajuste à vontade):
            # alerta se faltas (F) >= 6 OU presença < 70%
            total_marcado = cP + cF + cFJ
            pres_pct = (cP / total_marcado * 100) if total_marcado else 0
            alerta = "OK" if (cF < 6 and pres_pct >= 70) else "ENTRAR EM CONTATO"
            rows.append({
                "name": cand.nome,
                "marks": marks,
                "countP": cP,
                "countFJ": cFJ,
                "countF": cF,
                "alerta": alerta,
            })

        ctx = {
            "title": f"Matriz de presenças • {group.nome}",
            "group": group,
            "dates": dates,
            "rows": rows,
            "start_str": start_str or "",
            "end_str": end_str or "",
        }
        return render(request, "admin/crisma/group/attendance_matrix.html", ctx)
