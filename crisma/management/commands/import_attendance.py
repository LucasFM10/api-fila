# crisma/management/commands/import_attendance.py
import csv
import re
from pathlib import Path
from typing import List, Tuple

from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

# IMPORTANTE: ajuste o caminho do seu app/models se necessário
from crisma.models import Group, CrismaCandidate, Meeting, Attendance

DDMM_RE = re.compile(r"^\s*(\d{1,2})/(\d{1,2})\s*$")
ALLOWED_MARKS = {"P", "F", "FJ"}


class Command(BaseCommand):
    """
    Importa presença de um CSV no layout descrito pelo Lucas:

      • Linha 1 (index 0):
          - B1 = nome da sala/turma  → index [0][1]
          - C1..W1 = datas dd/mm     → index [0][2..22] (para na 1ª célula vazia ou não dd/mm)
      • Linha 2 (index 1): ignorar
      • A partir da linha 3 (index 2):
          - B = nome do crismando    → index [r][1]
          - interseções c/ as datas: P, F, FJ

    Regras de negócio:
      - Encontros (Meetings) são GLOBAIS (sem vínculo com turma).
      - 1 crismando ∈ 1 turma. Se aparecer em arquivo de outra turma, é movido.
      - FJ é tratado como ausência com justificativa ("FJ").

    Use --dry-run para não gravar no banco e apenas simular/printar.
    """

    help = "Importa frequência (cria Group/Candidate/Meeting global/Attendance) a partir do CSV no layout da Crisma."

    # ------------------------------------------------------------------ #
    #                               CLI                                  #
    # ------------------------------------------------------------------ #
    def add_arguments(self, parser):
        parser.add_argument("csv_path", type=str, help="Caminho do arquivo CSV")
        parser.add_argument("--year", type=int, default=2025, help="Ano para completar as datas (padrão: 2025)")
        parser.add_argument("--limit", type=int, default=4, help="Quantos crismandos imprimir (padrão: 4)")
        parser.add_argument("--dry-run", action="store_true", help="Não grava no banco; apenas simula e imprime")
        parser.add_argument("--verbose", action="store_true", help="Mostra passos detalhados de parsing")

    # ------------------------------------------------------------------ #
    #                             PARSING                                #
    # ------------------------------------------------------------------ #
    def _read_csv_rows(self, path: Path) -> List[List[str]]:
        """
        Lê o CSV usando:
          1) utf-8-sig (fallback latin-1)
          2) Sniffer para detectar delimitador (fallback ',')
        Retorna 'rows' (lista de listas de strings).
        """
        try:
            raw = path.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            raw = path.read_text(encoding="latin-1")

        # Detecta delimitador a partir da primeira linha
        try:
            first_line = raw.splitlines()[0]
            dialect = csv.Sniffer().sniff(first_line)
            delimiter = dialect.delimiter
        except Exception:
            delimiter = ","  # CSVs exportados do Sheets/Excel geralmente usam ','

        reader = csv.reader(raw.splitlines(), delimiter=delimiter)
        rows = []
        for row in reader:
            rows.append([("" if c is None else str(c)).strip() for c in row])
        return rows

    def _extract_group_and_dates(
        self,
        rows: List[List[str]],
        year: int,
        verbose: bool = False,
    ) -> Tuple[str, List[Tuple[int, str]]]:
        """
        **PONTO DE PARTIDA DO HEADER**
        Começa a busca na LINHA 1 (index 0):
          - Turma em B1 → index [0][1]
          - Datas em C1..W1 → index [0][2..22], formato dd/mm (para ao encontrar vazio ou não dd/mm)

        Retorna:
          - turma (str)
          - date_cols: lista de (col_idx, 'DD/MM/YYYY')
        """
        if verbose:
            self.stdout.write("==> Iniciando leitura do HEADER em: linha 1 (index 0)")
            self.stdout.write("    - Turma esperada em B1 (index [0][1])")
            self.stdout.write("    - Datas esperadas em C1..W1 (index [0][2..22])")

        if not rows or len(rows[0]) < 2:
            raise CommandError("CSV inesperado: não há células suficientes na linha 1 para B1.")

        turma = rows[0][1] or "(turma não encontrada)"

        # detecta datas a partir da coluna 2 (C) até 22 (W), parando na 1ª não dd/mm
        header = rows[0]
        date_cols: List[Tuple[int, str]] = []
        for c in range(2, min(23, len(header))):
            cell = (header[c] or "").strip()
            if not cell:
                if verbose:
                    self.stdout.write(f"    Interrompendo datas: célula vazia em col {c} (index base 0).")
                break
            m = DDMM_RE.match(cell)
            if not m:
                if verbose:
                    self.stdout.write(f"    Interrompendo datas: célula não dd/mm '{cell}' em col {c}.")
                break
            d, mth = int(m.group(1)), int(m.group(2))
            date_cols.append((c, f"{d:02d}/{mth:02d}/{year}"))

        if verbose:
            self.stdout.write(f"    Turma: {turma}")
            self.stdout.write(f"    {len(date_cols)} datas detectadas: {[d for _, d in date_cols]}")

        if not date_cols:
            raise CommandError("Nenhuma data (dd/mm) encontrada no header (C1..W1).")

        return turma, date_cols

    def _collect_students_from_sheet(
        self,
        rows: List[List[str]],
        verbose: bool = False,
    ) -> List[Tuple[int, str]]:
        """
        **PONTO DE PARTIDA DOS ALUNOS**
        Começa a busca de alunos na LINHA 3 (index 2), NOME em B (index 1).
        Para ao encontrar o primeiro nome vazio.

        Retorna lista [(row_idx, nome), ...].
        """
        if verbose:
            self.stdout.write("==> Iniciando leitura dos CRISMANDOS em: linha 3 (index 2), coluna B (index 1)")

        out: List[Tuple[int, str]] = []
        r = 2  # linha 3 no Excel
        while r < len(rows):
            # segurança para linhas curtas
            name = rows[r][1] if len(rows[r]) > 1 else ""
            if not name:
                if verbose:
                    self.stdout.write(f"    Parando na linha {r+1} (index {r}): nome vazio em B.")
                break
            out.append((r, name))
            r += 1

        if verbose:
            self.stdout.write(f"    Total de crismandos lidos: {len(out)}")
        return out

    # ------------------------------------------------------------------ #
    #                        IMPORT (CREATE/UPDATE)                      #
    # ------------------------------------------------------------------ #
    def _mark_attendance(self, raw: str) -> Tuple[bool, str]:
        """
        Converte marcação raw ('P', 'F', 'FJ', ...) em:
          - presente (bool)
          - justificativa (str)
        """
        v = (raw or "").strip().upper()
        if v == "P":
            return True, ""
        if v == "F":
            return False, ""
        if v == "FJ":
            return False, "FJ"
        return None, ""  # não reconhecido

    # ------------------------------------------------------------------ #
    #                               RUN                                  #
    # ------------------------------------------------------------------ #
    def handle(self, *args, **opts):
        path = Path(opts["csv_path"])
        year = int(opts["year"])
        limit = int(opts["limit"])
        dry_run = bool(opts["dry_run"])
        verbose = bool(opts["verbose"])

        if not path.exists():
            raise CommandError(f"Arquivo não encontrado: {path}")

        rows = self._read_csv_rows(path)
        if len(rows) < 3:
            raise CommandError("CSV muito curto: são necessárias pelo menos 3 linhas (header + 1 ignorada + alunos).")

        # 1) HEADER: turma e datas (PONTO DE PARTIDA DO HEADER)
        turma_name, date_cols = self._extract_group_and_dates(rows, year, verbose=verbose)

        # 2) ALUNOS: a partir da linha 3, B = nome (PONTO DE PARTIDA DOS ALUNOS)
        students = self._collect_students_from_sheet(rows, verbose=verbose)
        if not students:
            raise CommandError("Nenhum crismando encontrado a partir da linha 3 (coluna B).")

        # Apenas PRINT (amostra) no formato solicitado
        self.stdout.write(f"\nturma de nome: {turma_name}")
        for r_idx, name in students[:max(0, limit)]:
            itens = []
            for c_idx, date_str in date_cols:
                raw = rows[r_idx][c_idx] if c_idx < len(rows[r_idx]) else ""
                pres, just = self._mark_attendance(raw)
                if pres is None:
                    continue
                if just:
                    itens.append(f"{date_str} - {just}")
                else:
                    itens.append(f"{date_str} - {'P' if pres else 'F'}")
            self.stdout.write(f"presenças do crismando {name} : {' ; '.join(itens) if itens else '(sem marcações)'}")

        # 3) CRIAÇÃO NO BANCO (com transação)
        if dry_run:
            self.stdout.write(self.style.WARNING("\n-- DRY-RUN ATIVO: nenhuma alteração será gravada no banco."))
            # Mesmo em dry-run, mostramos o que *seria* feito:
            self._simulate_db_actions(turma_name, date_cols, students, rows, verbose=verbose)
            return

        with transaction.atomic():
            # Group (turma)
            group, _ = Group.objects.get_or_create(nome=turma_name)

            # Meetings (globais)
            meetings_by_date = {}
            for _, date_str in date_cols:
                meeting, _ = Meeting.objects.get_or_create(data=self._date_from_str(date_str))
                meetings_by_date[date_str] = meeting

            created_cand = 0
            updated_group = 0
            created_att = 0
            updated_att = 0

            for r_idx, name in students:
                cand, created = CrismaCandidate.objects.get_or_create(
                    nome=name,
                    defaults={"group": group},
                )
                if created:
                    created_cand += 1
                elif cand.group_id != group.id:
                    # Regra: um crismando só pode estar em uma turma → move para a turma do arquivo
                    cand.group = group
                    cand.save(update_fields=["group"])
                    updated_group += 1

                # Attendance para cada data
                for c_idx, date_str in date_cols:
                    raw = rows[r_idx][c_idx] if c_idx < len(rows[r_idx]) else ""
                    pres, just = self._mark_attendance(raw)
                    if pres is None:
                        continue
                    meeting = meetings_by_date[date_str]
                    # presente False para 'F' e 'FJ'. 'FJ' com justificativa = "FJ"
                    defaults = {"presente": bool(pres), "justificativa": just}
                    obj, created_flag = Attendance.objects.update_or_create(
                        meeting=meeting,
                        candidate=cand,
                        defaults=defaults,
                    )
                    if created_flag:
                        created_att += 1
                    else:
                        updated_att += 1

        self.stdout.write(
            self.style.SUCCESS(
                f"\nImportação concluída: cand criados={created_cand}, movidos de turma={updated_group}, "
                f"presenças criadas={created_att}, presenças atualizadas={updated_att}."
            )
        )

    # ------------------------------------------------------------------ #
    #                          HELPERS / UTILS                           #
    # ------------------------------------------------------------------ #
    def _simulate_db_actions(self, turma_name, date_cols, students, rows, verbose=False):
        """Mostra o que seria criado/atualizado, sem tocar no banco."""
        self.stdout.write("\n[S I M U L A Ç Ã O]")
        self.stdout.write(f"- Criaria/garantiria Group(turma) = '{turma_name}'")
        self.stdout.write(f"- Criaria/garantiria {len(date_cols)} Meeting(s) globais (1 por data)")
        self.stdout.write(f"- Processaria {len(students)} crismando(s)")
        if verbose:
            for r_idx, name in students[:10]:
                self.stdout.write(f"    • {name}")

    def _date_from_str(self, ddmmYYYY: str):
        """Converte 'DD/MM/YYYY' em date."""
        from datetime import datetime

        return datetime.strptime(ddmmYYYY, "%d/%m/%Y").date()
