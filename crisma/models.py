from django.db import models

class TimeStamped(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    class Meta:
        abstract = True

class Group(TimeStamped):
    nome = models.CharField(max_length=255, unique=True)
    patrono = models.CharField(max_length=255, blank=True)
    def __str__(self): return self.nome

class Guardian(TimeStamped):
    nome = models.CharField(max_length=255)
    def __str__(self): return self.nome

class CrismaCandidate(TimeStamped):
    # Requisito mínimo: apenas nome obrigatório
    nome = models.CharField(max_length=255)
    group = models.ForeignKey(Group, on_delete=models.PROTECT, related_name="crismandos")
    # Campos extras desde já (opcionais)
    nome_cracha = models.CharField(max_length=255, blank=True)
    data_nascimento = models.DateField(null=True, blank=True)
    endereco = models.TextField(blank=True)
    observacoes = models.TextField(blank=True)

    def __str__(self): return self.nome

class CandidateGuardian(TimeStamped):
    RELACAO = (
        ("mae", "Mãe"),
        ("pai", "Pai"),
        ("respon", "Responsável"),
        ("outro", "Outro"),
    )
    candidate = models.ForeignKey(CrismaCandidate, on_delete=models.CASCADE, related_name="responsaveis_vinculos")
    guardian = models.ForeignKey(Guardian, on_delete=models.CASCADE, related_name="candidatos_vinculos")
    relacao = models.CharField(max_length=16, choices=RELACAO, default="respon")
    class Meta:
        unique_together = [("candidate", "guardian", "relacao")]

class Contact(TimeStamped):
    PERSON_KIND = (("candidate", "Crismando"), ("guardian", "Responsável"))
    kind = models.CharField(max_length=16, choices=PERSON_KIND)
    candidate = models.ForeignKey(CrismaCandidate, null=True, blank=True, on_delete=models.CASCADE, related_name="contacts")
    guardian = models.ForeignKey(Guardian, null=True, blank=True, on_delete=models.CASCADE, related_name="contacts")
    type = models.CharField(max_length=32, default="phone")  # phone, email, etc
    value = models.CharField(max_length=64)                   # ex: WhatsApp
    label = models.CharField(max_length=64, blank=True)       # "Residencial", etc
    def __str__(self): return f"{self.type}={self.value}"

class Meeting(TimeStamped):
    # GLOBAL: um encontro único por data, válido para todas as turmas
    data = models.DateField(unique=True)
    tema = models.CharField(max_length=255, blank=True)
    class Meta: ordering = ["-data"]
    def __str__(self): return f"Encontro {self.data:%d/%m/%Y}"

class Attendance(TimeStamped):
    meeting = models.ForeignKey(Meeting, on_delete=models.CASCADE, related_name="presencas")
    candidate = models.ForeignKey(CrismaCandidate, on_delete=models.CASCADE, related_name="presencas")
    presente = models.BooleanField(default=True)
    justificativa = models.TextField(blank=True)
    class Meta:
        unique_together = [("meeting", "candidate")]

class AttendanceMatrix(models.Model):
    """Modelo não gerenciado, serve apenas para renderizar a matriz como Change List."""
    class Meta:
        managed = False
        verbose_name = "Matriz de presenças"
        verbose_name_plural = "Matriz de presenças"
