import { useState } from 'react'
import { useTranslation } from 'react-i18next'
import { useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import Alert from '@mui/material/Alert'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Dialog from '@mui/material/Dialog'
import DialogActions from '@mui/material/DialogActions'
import DialogContent from '@mui/material/DialogContent'
import DialogTitle from '@mui/material/DialogTitle'
import Chip from '@mui/material/Chip'
import MenuItem from '@mui/material/MenuItem'
import Paper from '@mui/material/Paper'
import Stack from '@mui/material/Stack'
import Table from '@mui/material/Table'
import TableBody from '@mui/material/TableBody'
import TableCell from '@mui/material/TableCell'
import TableContainer from '@mui/material/TableContainer'
import TableHead from '@mui/material/TableHead'
import TableRow from '@mui/material/TableRow'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import ArrowDownwardIcon from '@mui/icons-material/ArrowDownward'
import ArrowUpwardIcon from '@mui/icons-material/ArrowUpward'
import EditNoteIcon from '@mui/icons-material/EditNote'
import PlaceIcon from '@mui/icons-material/Place'

import {
  getAllPunches,
  getEmployee,
  getPunches,
  PAGE_SIZE,
  requestCorrection,
} from '../../services/api.js'
import { alFallar } from '../../services/stale.js'
import EmployeePicker from '../../components/EmployeePicker.jsx'
import { PickFilter } from '../../components/filters.jsx'
import { PUNCH_TYPES, SOURCE_OPTIONS } from '../../components/punches.js'
import {
  Empty,
  ErrorNote,
  Loading,
  PageHeader,
  Pager,
  SourceChip,
} from '../../components/common.jsx'
import { firstOfThisMonth, today } from '../../components/format.js'
import { dateOf, instantFromLocal, timeOf, timeOfWithSeconds } from '../../components/format.js'
import { useAuth } from '../../hooks/useAuth.js'
import { alCatalogo } from '../../i18n/index.js'
import { enlaceAlMapa } from '../../services/ubicacion.js'

/** Groups the flat list of events by local day, newest first.
 *
 *  The API returns events; a person reads days. Doing it here rather than
 *  server-side keeps the endpoint honest --- it returns the record as stored ---
 *  and the grouping is presentation.
 */
/** Las filas de un listado de fichajes.
 *
 *  `conFecha` porque hay dos vistas: agrupada por día ---y entonces la fecha va
 *  en el encabezado del grupo--- o plana, y entonces cada fila tiene que decir
 *  de qué día es. La plana existe porque el volcado de toda la empresa se
 *  pagina por fichaje, y agrupar por día encima de eso partía el día del borde
 *  entre dos páginas.
 */
function TablaDeFichajes({ eventos, employee, zone, conFecha = false, setCorrecting }) {
  const { t } = useTranslation()
  return (
    <TableContainer component={Paper} variant="outlined" sx={{ overflowX: 'auto' }}>
      <Table size="small">
        <TableHead>
          <TableRow>
            {conFecha && <TableCell sx={{ width: 118 }}>{t('Fecha')}</TableCell>}
            <TableCell sx={{ width: 92 }}>{t('Hora')}</TableCell>
            <TableCell sx={{ width: 110 }}>{t('Tipo')}</TableCell>
            {!employee && <TableCell>{t('Persona')}</TableCell>}
            <TableCell align="right">{t('Origen')}</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {eventos.map((punch) => (
            <TableRow
              key={punch.id}
              hover
              sx={{
                // A voided event stays in the list, struck through:
                // hiding it would misrepresent the record.
                ...(punch.is_active === false && {
                  opacity: 0.5,
                  textDecoration: 'line-through',
                }),
              }}
            >
              {conFecha && (
                <TableCell sx={{ fontVariantNumeric: 'tabular-nums' }}>
                  {dateOf(punch.timestamp)}
                </TableCell>
              )}
              <TableCell sx={{ fontVariantNumeric: 'tabular-nums', fontWeight: 600 }}>
                {timeOf(punch.timestamp, punch.time_zone ?? zone)}
              </TableCell>
              <TableCell>
                <Chip
                  size="small"
                  variant={punch.punch_type === 'IN' ? 'filled' : 'outlined'}
                  color={punch.punch_type === 'IN' ? 'success' : 'default'}
                  icon={
                    punch.punch_type === 'IN' ? (
                      <ArrowDownwardIcon sx={{ fontSize: 14 }} />
                    ) : (
                      <ArrowUpwardIcon sx={{ fontSize: 14 }} />
                    )
                  }
                  label={punch.punch_type === 'IN' ? t('Entrada') : t('Salida')}
                  sx={{ height: 22, fontSize: '0.72rem' }}
                />
              </TableCell>
              {!employee && (
                <TableCell>
                  <Typography variant="body2">{punch.employee_name ?? '—'}</Typography>
                </TableCell>
              )}
              <TableCell align="right">
                <Stack
                  direction="row"
                  sx={{ gap: 1, justifyContent: 'flex-end', alignItems: 'center' }}
                >
                  <SourceChip source={punch.source} />
                  {/* Dónde se fichó, si la empresa lo guarda. */}
                  {punch.location && (
                    <Button
                      size="small"
                      component="a"
                      href={enlaceAlMapa(punch.location)}
                      target="_blank"
                      rel="noopener noreferrer"
                      startIcon={<PlaceIcon fontSize="small" />}
                      sx={{ minWidth: 0, px: 1 }}
                      aria-label={t('Ver en el mapa dónde fichó {{quien}} a las {{hora}}', {
                        quien: punch.employee_name,
                        hora: timeOfWithSeconds(punch.timestamp, punch.time_zone ?? zone),
                      })}
                    >
                      {t('Mapa')}
                    </Button>
                  )}
                  {punch.is_active !== false && setCorrecting && (
                    <Button
                      size="small"
                      sx={{ minWidth: 0, px: 1 }}
                      // Cuál. Cuarenta y siete botones «Corregir»
                      // seguidos no dicen de qué fichaje son, y quien
                      // navega con lector de pantalla oye eso.
                      //
                      // Al segundo, y diciendo si es entrada o salida:
                      // hasta el minuto no basta. Una persona puede
                      // tener cuatro fichajes dentro del mismo minuto
                      // ---entrar, salir, volver--- y entonces los
                      // cuatro botones se oían exactamente igual.
                      aria-label={t('Corregir la {{tipo}} de {{quien}} de las {{hora}}', {
                        tipo: punch.punch_type === 'IN' ? t('entrada') : t('salida'),
                        quien: punch.employee_name,
                        hora: timeOfWithSeconds(punch.timestamp, punch.time_zone ?? zone),
                      })}
                      onClick={() => setCorrecting({ punch })}
                    >
                      {t('Corregir')}
                    </Button>
                  )}
                </Stack>
              </TableCell>
            </TableRow>
          ))}
        </TableBody>
      </Table>
    </TableContainer>
  )
}

function byDay(punches, zone) {
  const groups = new Map()
  for (const punch of punches) {
    // El día de quien lo vivió. Con la zona de la empresa, un fichaje de las
    // 23:30 en una delegación de Las Palmas caía en el día siguiente, que es
    // el de la central y no el suyo.
    const day = new Date(punch.timestamp).toLocaleDateString('sv-SE', {
      timeZone: punch.time_zone ?? zone,
    })
    if (!groups.has(day)) groups.set(day, [])
    groups.get(day).push(punch)
  }
  return [...groups.entries()].sort((a, b) => b[0].localeCompare(a[0]))
}

/** Filing a correction from the panel.
 *
 *  ADR-0014: a manager may correct without a prior request, but through the
 *  same procedure and the same mandatory reason. Nobody touches a time without
 *  leaving why --- and the record keeps who it concerns and who filed it as two
 *  separate facts.
 */
function CorrectionDialog({
  open,
  employee,
  employeeName,
  punch,
  zone,
  onClose,
  onSubmit,
  saving,
  error,
}) {
  const { t } = useTranslation()
  // La zona de la persona, no la del navegador de quien corrige: la del
  // fichaje si lo hay; si no, la de su ficha; y si no, la de la empresa.
  const { data: ficha } = useQuery({
    queryKey: ['employee', employee],
    queryFn: () => getEmployee(employee),
    enabled: open && !punch && Boolean(employee),
  })
  const suZona = punch?.time_zone ?? ficha?.effective_time_zone ?? zone
  const [form, setForm] = useState({ kind: 'ADD', proposed_type: 'OUT', when: '', reason: '' })
  const [loaded, setLoaded] = useState(null)

  const key = punch?.id ?? employee ?? 'new'
  if (open && loaded !== key) {
    setLoaded(key)
    setForm({
      kind: punch ? 'MODIFY' : 'ADD',
      proposed_type: punch?.punch_type ?? 'OUT',
      when: '',
      reason: '',
    })
  }
  if (!open && loaded !== null) setLoaded(null)

  const set = (field) => (event) => setForm({ ...form, [field]: event.target.value })
  // From the punch when there is one, otherwise from whoever is filtered: the
  // list of people no longer lives on this page, so the name comes down as a
  // name rather than being looked up in it.
  const subject = punch?.employee_name ?? employeeName ?? ''

  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="sm">
      <form
        onSubmit={(event) => {
          event.preventDefault()
          onSubmit({
            employee: punch?.employee ?? employee,
            target: punch?.id,
            kind: form.kind,
            proposed_type: form.kind === 'ADD' ? form.proposed_type : undefined,
            proposed_timestamp: instantFromLocal(form.when, suZona),
            reason: form.reason,
          })
        }}
      >
        <DialogTitle>
          {subject
            ? t('Corregir el registro de {{quien}}', { quien: subject })
            : t('Corregir el registro')}
        </DialogTitle>
        <DialogContent>
          <ErrorNote error={error} />
          <Typography variant="body2" color="text.secondary" sx={{ mb: 2 }}>
            {t(
              'No se aplica todavía: se le propone a {{quien}} y cambia cuando lo acepte. Queda registrada con tu nombre, el momento y el motivo, y el fichaje original no se borra.',
              { quien: subject || t('la persona') },
            )}
          </Typography>
          <Stack sx={{ gap: 2, pt: 0.5 }}>
            {punch ? (
              <Alert severity="info" variant="outlined">
                {t('Fichaje seleccionado: {{tipo}} de las {{hora}} del {{fecha}}', {
                  tipo: punch.punch_type === 'IN' ? t('entrada') : t('salida'),
                  hora: timeOf(punch.timestamp, suZona),
                  fecha: dateOf(punch.timestamp, { timeZone: suZona }),
                })}
              </Alert>
            ) : (
              <TextField
                select
                label={t('Qué falta')}
                value={form.proposed_type}
                onChange={set('proposed_type')}
              >
                <MenuItem value="IN">{t('Una entrada')}</MenuItem>
                <MenuItem value="OUT">{t('Una salida')}</MenuItem>
              </TextField>
            )}

            {punch && (
              <TextField select label={t('Qué hacer')} value={form.kind} onChange={set('kind')}>
                <MenuItem value="MODIFY">{t('Cambiar la hora')}</MenuItem>
                <MenuItem value="VOID">{t('Anular el fichaje')}</MenuItem>
              </TextField>
            )}

            {form.kind !== 'VOID' && (
              <TextField
                required
                fullWidth
                type="datetime-local"
                label={
                  suZona ? t('Hora real, en hora de {{zona}}', { zona: suZona }) : t('Hora real')
                }
                value={form.when}
                onChange={set('when')}
                slotProps={{ inputLabel: { shrink: true } }}
                helperText={t('No puede ser una hora futura.')}
              />
            )}

            <TextField
              required
              fullWidth
              multiline
              minRows={3}
              label={t('Motivo')}
              placeholder={t(
                'Por ejemplo: el operario avisó de que la tableta estaba sin batería.',
              )}
              value={form.reason}
              onChange={set('reason')}
              helperText={t(
                'Obligatorio. Una corrección sin motivo no se distingue de una manipulación.',
              )}
            />
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={onClose} color="inherit">
            {t('Cancelar')}
          </Button>
          <Button type="submit" variant="contained" disabled={saving}>
            {t('Registrar corrección')}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  )
}

export default function Timesheet() {
  const { t } = useTranslation()
  const { session } = useAuth()
  // Respaldo. La hora de cada fila sale del propio fichaje, que dice en qué
  // huso se vivió: un volcado mezcla gente de varias delegaciones y una sola
  // zona para todas las filas es una hora inventada para parte de ellas.
  const zone = session?.tenant?.time_zone
  const queryClient = useQueryClient()

  const [employee, setEmployee] = useState('')
  const [employeeName, setEmployeeName] = useState('')
  const [correcting, setCorrecting] = useState(null) // {punch} | {} = new event
  // La asesoría lee el registro, no lo corrige: el API se lo niega, así que
  // tampoco se le ofrece el botón.
  const puedeCorregir = session?.user?.role !== 'ADVISOR'
  const [error, setError] = useState(null)
  // Lo que se acaba de proponer. El fichaje no cambia hasta que la persona lo
  // acepta (art. 4.b), así que cerrar el diálogo sin más se leía como un fallo:
  // la hora seguía igual y nada decía dónde había ido a parar la corrección.
  const [propuesta, setPropuesta] = useState(null)
  const navigate = useNavigate()

  // A month by default rather than everything. The screen used to ask for the
  // whole history and show whichever fifty rows came back first, with no way to
  // reach the rest: about a day and a half of a small company's punches, under
  // a heading claiming to be the record as stored.
  const [from, setFrom] = useState(firstOfThisMonth)
  const [to, setTo] = useState(today)
  const [page, setPage] = useState(1)
  //: Tipo y origen. El origen era una columna que se enseñaba y no se podía
  //: usar para buscar --- y es justo por lo que alguien entra aquí: «enséñame
  //: los que registró el terminal», «los que hizo una aplicación en su
  //: nombre». Esas dos son las que la Inspección mira primero.
  const [kind, setKind] = useState('')
  const [source, setSource] = useState('')

  const filters = {
    employee: employee || undefined,
    punch_type: kind || undefined,
    source: source || undefined,
    date_from: from,
    date_to: to,
  }

  // Dos vistas, porque son dos preguntas distintas y solo una se puede agrupar
  // por día sin mentir.
  //
  // Con una persona elegida se mira su jornada, y ahí el día es la unidad: se
  // trae el periodo entero. Cortar cada cincuenta fichajes partía el día del
  // borde entre dos páginas ---medido en la demo: 34 fichajes de esa persona y
  // ese mismo día se iban a la siguiente--- y el día aparecía dos veces, con la
  // mitad de sus horas cada vez, sin nada que lo dijera.
  //
  // Sin persona esto es un volcado de toda la empresa: se pagina por fichaje,
  // que es la unidad que se lista, y cada fila lleva su fecha. Agrupar por día
  // aquí encima de una paginación por fichaje era justo lo que producía el día
  // repetido.
  const porDia = Boolean(employee)

  const { data, isLoading } = useQuery({
    queryKey: ['punches', { ...filters, page: porDia ? 'todo' : page }],
    queryFn: () =>
      porDia
        ? getAllPunches({ ...filters, ordering: '-timestamp' })
        : getPunches({ ...filters, page, ordering: '-timestamp' }),
    placeholderData: (previous) => previous,
  })

  // Any change to what is being asked for starts at the first page again:
  // staying on page 4 of a narrower range shows an empty screen that looks like
  // "there is nothing here".
  const rephrase = (set) => (value) => {
    set(value)
    setPage(1)
  }

  const refrescar = () => {
    queryClient.invalidateQueries({ queryKey: ['punches'] })
    queryClient.invalidateQueries({ queryKey: ['corrections'] })
    queryClient.invalidateQueries({ queryKey: ['overview'] })
  }

  const correct = useMutation({
    mutationFn: requestCorrection,
    onSuccess: (hecha) => {
      setCorrecting(null)
      setError(null)
      setPropuesta(hecha)
      refrescar()
    },
    onError: alFallar(setError, refrescar),
  })

  const rows = data?.rows ?? []
  const days = porDia ? byDay(rows, zone) : []
  // El periodo de una persona cabe entero salvo que alguien pida medio año. Si
  // no cabe hay que decirlo: un volcado recortado en silencio se lee como si
  // esos días no se hubiera fichado.
  const faltan = porDia && (data?.hasMore ?? false)

  return (
    <>
      <PageHeader
        title={t('Fichajes')}
        subtitle={t(
          'El registro tal y como está guardado. Un fichaje anulado sigue siendo legible: no se borra nada.',
        )}
        action={
          employee &&
          puedeCorregir && (
            <Button
              variant="outlined"
              startIcon={<EditNoteIcon />}
              onClick={() => setCorrecting({})}
            >
              {t('Corregir')}
            </Button>
          )
        }
      />

      <ErrorNote error={error} onClose={() => setError(null)} />

      <Stack
        direction={{ xs: 'column', sm: 'row' }}
        sx={{ gap: 2, mb: 2, alignItems: { sm: 'flex-start' } }}
      >
        <EmployeePicker
          size="small"
          value={employee}
          onChange={(id, person) => {
            rephrase(setEmployee)(id)
            setEmployeeName(
              person && !person.__everyone
                ? `${person.first_name} ${person.last_name}`.trim() || person.email
                : '',
            )
          }}
          everyoneLabel={t('Toda la empresa')}
          sx={{ minWidth: 260 }}
        />
        <TextField
          size="small"
          type="date"
          label={t('Desde')}
          value={from}
          onChange={(event) => rephrase(setFrom)(event.target.value)}
          slotProps={{ inputLabel: { shrink: true } }}
        />
        <TextField
          size="small"
          type="date"
          label={t('Hasta')}
          value={to}
          onChange={(event) => rephrase(setTo)(event.target.value)}
          slotProps={{ inputLabel: { shrink: true } }}
          error={to < from}
          helperText={to < from ? t('Va antes que la inicial.') : ' '}
        />
        <PickFilter
          label={t('Tipo')}
          value={kind}
          onChange={rephrase(setKind)}
          options={PUNCH_TYPES.map((tipo) => ({ ...tipo, label: t(tipo.label) }))}
          all={t('Todos')}
          width={140}
        />
        <PickFilter
          label={t('Origen')}
          value={source}
          onChange={rephrase(setSource)}
          options={SOURCE_OPTIONS.map((origen) => ({ ...origen, label: t(origen.label) }))}
          all={t('Todos')}
          width={170}
        />
      </Stack>

      {propuesta && (
        <Alert
          severity="success"
          sx={{ mb: 2 }}
          onClose={() => setPropuesta(null)}
          action={
            propuesta.status === 'AWAITING_EMPLOYEE' && (
              <Button
                color="inherit"
                size="small"
                onClick={() => navigate('/panel/decisiones', { state: { pestaña: 'sin-acuerdo' } })}
              >
                {t('Ver la propuesta')}
              </Button>
            )
          }
        >
          {propuesta.status === 'AWAITING_EMPLOYEE'
            ? t(
                'Corrección propuesta a {{quien}}. El fichaje no cambia hasta que la acepte; mientras, está en «Por decidir», pestaña «Sin acuerdo».',
                { quien: propuesta.employee_name },
              )
            : t(
                'Corrección registrada. El fichaje no cambia hasta que se apruebe en «Por decidir».',
              )}
        </Alert>
      )}

      {faltan && (
        <Alert severity="warning" variant="outlined" sx={{ mb: 2 }}>
          {t(
            'Este periodo tiene más fichajes de los que caben aquí, así que no los estás viendo todos. Acorta las fechas para verlo completo.',
          )}
        </Alert>
      )}

      {isLoading ? (
        <Loading rows={6} />
      ) : rows.length === 0 ? (
        <Empty>{t('No hay fichajes en ese periodo.')}</Empty>
      ) : !porDia ? (
        <TablaDeFichajes
          eventos={rows}
          employee={employee}
          zone={zone}
          conFecha
          setCorrecting={puedeCorregir ? setCorrecting : null}
        />
      ) : (
        <Stack sx={{ gap: 2 }}>
          {days.map(([day, events]) => (
            <Box key={day}>
              <Typography
                variant="caption"
                color="text.secondary"
                sx={{
                  display: 'block',
                  mb: 0.75,
                  textTransform: 'uppercase',
                  letterSpacing: '0.06em',
                }}
              >
                {dateOf(day, { weekday: 'long', year: 'numeric' })}
              </Typography>

              <TablaDeFichajes
                eventos={events}
                employee={employee}
                zone={zone}
                setCorrecting={puedeCorregir ? setCorrecting : null}
              />
            </Box>
          ))}
        </Stack>
      )}

      {/* Solo en el volcado: la vista de una persona trae el periodo entero. */}
      {!porDia && (
        <Pager
          count={data?.count ?? 0}
          page={page}
          pageSize={PAGE_SIZE}
          onChange={setPage}
          noun={{ singular: alCatalogo('fichaje'), plural: alCatalogo('fichajes') }}
        />
      )}

      <CorrectionDialog
        open={correcting !== null}
        punch={correcting?.punch}
        zone={zone}
        employee={employee}
        employeeName={employeeName}
        saving={correct.isPending}
        error={error}
        onClose={() => {
          setCorrecting(null)
          setError(null)
        }}
        onSubmit={correct.mutate}
      />
    </>
  )
}
