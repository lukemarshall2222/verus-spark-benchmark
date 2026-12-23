package body Elaboration
  with SPARK_Mode
is
   X : Small := Small (C + 1);
   procedure Nested is
      package Local is
         Y : Small := Small (X + 1);
      end Local;
   begin
      null;
   end Nested;
begin
   X := Small (X + 1);
end Elaboration;

