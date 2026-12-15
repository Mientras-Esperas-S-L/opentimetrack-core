import { useState } from 'react'
import { Trans, useTranslation } from 'react-i18next'

import { plural } from '../../components/format.js'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import Box from '@mui/material/Box'
import Button from '@mui/material/Button'
import Chip from '@mui/material/Chip'
import Dialog from '@mui/material/Dialog'
import DialogActions from '@mui/material/DialogActions'
import DialogContent from '@mui/material/DialogContent'
import DialogTitle from '@mui/material/DialogTitle'
import FormControlLabel from '@mui/material/FormControlLabel'
import IconButton from '@mui/material/IconButton'
import Paper from '@mui/material/Paper'
import Stack from '@mui/material/Stack'
import Switch from '@mui/material/Switch'
import TextField from '@mui/material/TextField'
import Typography from '@mui/material/Typography'
import AddIcon from '@mui/icons-material/Add'
import DeleteIcon from '@mui/icons-material/Delete'

import {
  createShiftPattern,
  deleteShiftPattern,
  getShiftPatterns,
  updateShiftPattern,
} from '../../services/api.js'
import { ConfirmDialog, Empty, ErrorNote, Loading, PageHeader } from '../../components/common.jsx'
import { useAuth } from '../../hooks/useAuth.js'

const PALETTE = ['#1b5e4a', '#b0533a', '#2e5f8a', '#7a4b8f', '#8a6d2e', '#4a4a4a']

/** Minutes of a span, treating an end before the start as crossing midnight ---
 *  a night shift, not a mistake. Mirrors the server so the preview matches what
 *  gets saved. */
function spanMinutes(start, end) {
  const [sh, sm] = start.split(':').map(Number)
  const [eh, em] = end.split(':').map(Number)
  const diff = eh * 60 + em - (sh * 60 + sm)
  return diff > 0 ? diff : diff + 1440
}

const hhmm = (minutes) => `${Math.floor(minutes / 60)}h${minutes % 60 ? ` ${minutes % 60}m` : ''}`

function PatternDialog({ open, pattern, onClose, onSave, saving, error }) {
  const { t } = useTranslation()
  const [form, setForm] = useState(null)
  const [loaded, setLoaded] = useState(null)

  if (open && loaded !== (pattern?.id ?? 'new')) {
    setLoaded(pattern?.id ?? 'new')
    setForm({
      name: pattern?.name ?? '',
      colour: pattern?.colour ?? PALETTE[0],
      segments: pattern?.segments ?? [{ start: '08:00', end: '16:00' }],
      flexible: pattern?.flexible ?? false,
    })
  }
  if (!open && loaded !== null) setLoaded(null)
  if (!form) return null

  const setSpan = (index, field) => (event) => {
    const segments = form.segments.map((span, i) =>
      i === index ? { ...span, [field]: event.target.value } : span,
    )
    setForm({ ...form, segments })
  }

  const total = form.segments.reduce((sum, s) => sum + spanMinutes(s.start, s.end), 0)
  const crossesMidnight = form.segments.some((s) => s.end <= s.start)

  return (
    <Dialog open={open} onClose={onClose} fullWidth maxWidth="sm">
      <form
        onSubmit={(event) => {
          event.preventDefault()
          onSave(form)
        }}
      >
        <DialogTitle>{pattern ? t('Editar turno') : t('Nuevo turno')}</DialogTitle>
        <DialogContent>
          <ErrorNote error={error} />
          <Stack sx={{ gap: 2, pt: 1 }}>
            <TextField
              autoFocus
              required
              fullWidth
              label={t('Nombre')}
              placeholder={t('Mañana, Noche, Partida…')}
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
            />

            <Box>
              <Typography variant="caption" color="text.secondary">
                {t('Tramos horarios')}
              </Typography>
              <Stack sx={{ gap: 1, mt: 0.5 }}>
                {form.segments.map((span, index) => (
                  <Stack key={index} direction="row" sx={{ gap: 1, alignItems: 'center' }}>
                    <TextField
                      size="small"
                      type="time"
                      label={t('Desde')}
                      value={span.start}
                      onChange={setSpan(index, 'start')}
                      slotProps={{ inputLabel: { shrink: true } }}
                    />
                    <TextField
                      size="small"
                      type="time"
                      label={t('Hasta')}
                      value={span.end}
                      onChange={setSpan(index, 'end')}
                      slotProps={{ inputLabel: { shrink: true } }}
                    />
                    <Typography variant="caption" color="text.secondary" sx={{ minWidth: 52 }}>
                      {hhmm(spanMinutes(span.start, span.end))}
                    </Typography>
                    {form.segments.length > 1 && (
                      <IconButton
                        size="small"
                        aria-label={t('Quitar tramo')}
                        onClick={() =>
                          setForm({
                            ...form,
                            segments: form.segments.filter((_, i) => i !== index),
                          })
                        }
                      >
                        <DeleteIcon fontSize="small" />
                      </IconButton>
                    )}
                  </Stack>
                ))}
              </Stack>
              <Button
                size="small"
                startIcon={<AddIcon />}
                sx={{ mt: 1 }}
                onClick={() =>
                  setForm({
                    ...form,
                    segments: [...form.segments, { start: '15:00', end: '19:00' }],
                  })
                }
              >
                {t('Añadir tramo')}
              </Button>
              <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
                <Trans
                  i18nKey="Dos tramos = jornada partida. Total: <destacado>{{total}}</destacado>."
                  values={{ total: hhmm(total) }}
                  components={{ destacado: <strong /> }}
                />
                {crossesMidnight &&
                  ` ${t('Un tramo cruza la medianoche: se cuenta como turno de noche.')}`}
              </Typography>
            </Box>

            <Box>
              <FormControlLabel
                control={
                  <Switch
                    checked={form.flexible}
                    onChange={(e) => setForm({ ...form, flexible: e.target.checked })}
                  />
                }
                label={t('Horario flexible')}
              />
              <Typography variant="caption" color="text.secondary" sx={{ display: 'block' }}>
                {t(
                  'La hora de entrada es una referencia: se avisa a esa hora si no se ha fichado, nunca cuenta como retraso y se avisa de fichar la salida al cumplir las horas, contadas desde que se entró. Vale también para los días ya puestos en el cuadrante.',
                )}
              </Typography>
            </Box>

            <Box>
              <Typography variant="caption" color="text.secondary">
                {t('Color en el cuadrante')}
              </Typography>
              <Stack direction="row" sx={{ gap: 1, mt: 0.5 }}>
                {PALETTE.map((colour) => (
                  <Box
                    key={colour}
                    onClick={() => setForm({ ...form, colour })}
                    sx={{
                      width: 30,
                      height: 30,
                      borderRadius: 1,
                      bgcolor: colour,
                      cursor: 'pointer',
                      outline: form.colour === colour ? '2px solid' : 'none',
                      outlineColor: 'text.primary',
                      outlineOffset: 2,
                    }}
                  />
                ))}
              </Stack>
              <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
                {t('El color acompaña al nombre; nunca es lo único que identifica un turno.')}
              </Typography>
            </Box>
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button onClick={onClose} color="inherit">
            {t('Cancelar')}
          </Button>
          <Button type="submit" variant="contained" disabled={saving}>
            {t('Guardar')}
          </Button>
        </DialogActions>
      </form>
    </Dialog>
  )
}

export default function ShiftPatterns() {
  const { t } = useTranslation()
  const queryClient = useQueryClient()
  const { session } = useAuth()
  const isAdmin = session?.user?.role === 'ADMIN'

  const [editing, setEditing] = useState(undefined)
  const [error, setError] = useState(null)
  const [confirming, setConfirming] = useState(null)

  const { data: patterns, isLoading } = useQuery({
    queryKey: ['shift-patterns'],
    queryFn: getShiftPatterns,
  })

  const refresh = () => queryClient.invalidateQueries({ queryKey: ['shift-patterns'] })

  const save = useMutation({
    mutationFn: (payload) =>
      editing ? updateShiftPattern(editing.id, payload) : createShiftPattern(payload),
    onSuccess: () => {
      setEditing(undefined)
      setError(null)
      refresh()
    },
    onError: setError,
  })

  const remove = useMutation({
    mutationFn: deleteShiftPattern,
    onSuccess: refresh,
    onError: setError,
  })

  const rows = patterns ?? []

  return (
    <>
      <PageHeader
        title={t('Turnos')}
        subtitle={t(
          'Las formas de jornada que se repiten. Cambiar una no reescribe los días ya publicados: el cuadrante guarda las horas con las que se creó.',
        )}
        action={
          isAdmin && (
            <Button variant="contained" startIcon={<AddIcon />} onClick={() => setEditing(null)}>
              {t('Nuevo turno')}
            </Button>
          )
        }
      />

      <ErrorNote error={error} onClose={() => setError(null)} />

      {isLoading ? (
        <Loading rows={3} />
      ) : rows.length === 0 ? (
        <Empty>{t('Todavía no hay turnos definidos.')}</Empty>
      ) : (
        // Lista de verdad, no cajas sueltas: un lector de pantalla anuncia
        // «lista de 8 turnos» y avisa al salir de ella, en vez de leer del
        // tirón. De paso cada turno pasa a ser direccionable por su rol.
        <Box
          component="ul"
          sx={{
            display: 'grid',
            gap: 1.5,
            gridTemplateColumns: { xs: '1fr', md: '1fr 1fr' },
            listStyle: 'none',
            m: 0,
            p: 0,
          }}
        >
          {rows.map((pattern) => (
            <Paper component="li" key={pattern.id} variant="outlined" sx={{ p: 2 }}>
              <Stack direction="row" sx={{ gap: 2, alignItems: 'flex-start' }}>
                <Box
                  sx={{
                    width: 8,
                    alignSelf: 'stretch',
                    borderRadius: 1,
                    bgcolor: pattern.colour,
                    flexShrink: 0,
                  }}
                />
                <Box sx={{ flexGrow: 1, minWidth: 0 }}>
                  <Typography sx={{ fontWeight: 600 }}>{pattern.name}</Typography>
                  <Typography variant="body2" color="text.secondary">
                    {pattern.segments.map((s) => `${s.start}–${s.end}`).join(' y ')}
                  </Typography>
                  <Stack direction="row" sx={{ gap: 1, mt: 1, flexWrap: 'wrap' }}>
                    <Chip size="small" variant="outlined" label={hhmm(pattern.minutes)} />
                    {pattern.flexible && (
                      <Chip size="small" color="primary" variant="outlined" label={t('Flexible')} />
                    )}
                  </Stack>
                </Box>
                {isAdmin && (
                  <Stack direction="row" sx={{ gap: 0.5, flexShrink: 0 }}>
                    <Button
                      size="small"
                      aria-label={t('Editar {{cual}}', { cual: pattern.name })}
                      onClick={() => setEditing(pattern)}
                    >
                      {t('Editar')}
                    </Button>
                    <Button
                      size="small"
                      color="inherit"
                      onClick={() =>
                        setConfirming({
                          title: t('Eliminar turno'),
                          body: pattern.name,
                          // SET_NULL, so nothing published disappears: the days
                          // stay and stop naming a shift. Which is exactly the
                          // sort of thing somebody should hear before, not find
                          // out afterwards looking at a blank cuadrante.
                          detail: pattern.shifts_count
                            ? t(
                                'Hay {{cuantos}} {{unidad}} del cuadrante con este turno. No se borran: dejan de llevar nombre de turno, y sus horas siguen contando.',
                                {
                                  cuantos: pattern.shifts_count,
                                  unidad: plural(pattern.shifts_count, t('día'), t('días')),
                                },
                              )
                            : t(
                                'No está puesto en ningún día del cuadrante. No se puede deshacer.',
                              ),
                          verb: t('Eliminar'),
                          run: () => remove.mutate(pattern.id),
                        })
                      }
                      disabled={remove.isPending}
                      // Cuál se elimina. Es el rótulo donde más caro sale que
                      // se repita: siete «Eliminar» seguidos y quien no ve la
                      // pantalla no sabe cuál está a punto de pulsar.
                      aria-label={t('Eliminar {{cual}}', { cual: pattern.name })}
                    >
                      {t('Eliminar')}
                    </Button>
                  </Stack>
                )}
              </Stack>
            </Paper>
          ))}
        </Box>
      )}

      <PatternDialog
        open={editing !== undefined}
        pattern={editing}
        saving={save.isPending}
        error={error}
        onClose={() => {
          setEditing(undefined)
          setError(null)
        }}
        onSave={save.mutate}
      />
      <ConfirmDialog
        request={confirming}
        busy={remove.isPending}
        onClose={() => setConfirming(null)}
      />
    </>
  )
}
